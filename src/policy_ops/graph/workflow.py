import asyncio
import json
from contextlib import closing
from decimal import Decimal

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from mcp import Client

from policy_ops.domain.tau_retail import compact
from policy_ops.graph.assertions import assert_post_write_invariants, validate_write_precheck
from policy_ops.graph.state import RunState, freeze_write
from policy_ops.knowledge.memory_store import append_pre_reply_recall, recall_memories
from policy_ops.knowledge.rag_pipeline import search
from policy_ops.llm.client import BudgetExceeded
from policy_ops.mcp_server.auth_guard import ToolFailure
from policy_ops.mcp_server.biz_db import connect, write_transaction
from policy_ops.mcp_server.server import Identities, WRITE_MODELS, create_server
from policy_ops.skills.loader import META_TOOLS, SYSTEM, SkillSession


def record_event(path, thread, event, payload):
    raw = compact(payload)
    with closing(connect(path)) as db, write_transaction(db):
        db.execute("""INSERT INTO sse_events(thread_id,event_type,payload_json)
                      SELECT ?,?,? WHERE NOT EXISTS
                      (SELECT 1 FROM sse_events WHERE thread_id=? AND event_type=? AND payload_json=?)""",
                   (thread,event,raw,thread,event,raw))


async def commit_approved(client, path, pending):
    decision = WRITE_MODELS[pending["action_name"]].model_validate(pending)
    response = await client.call_tool(decision.action_name, {"decision":pending})
    body = response.structured_content
    if body is None:
        raise RuntimeError(f"MCP write failed: {response.content}")
    if body["ok"]:
        receipt = body["data"]
    else:
        error = body["error"]
        if error["code"] != "duplicate_action" or error.get("status") != "done":
            raise ToolFailure(error["code"])
        receipt = error["receipt"]
    verified = await asyncio.to_thread(assert_post_write_invariants,path,decision,receipt)
    return {"receipt":receipt, "invariants_passed":verified}


def build_graph(path, actor, llm_factory, saver, continue_after_commit: bool = False):
    identities = Identities(stdio=actor)
    read_server = create_server(path, identities, transport="stdio")

    def finish(s, status, event, result):
        record_event(path,s["thread_id"],event,result)
        return {"status":status, "result":result}

    def pre_reply_recall(s):
        with closing(connect(path)) as db:
            chunks = search(db,s["request"],strategy="v1-rrf",tenant_id=actor.tenant_id,as_of_date=s["as_of_date"],limit=3)
            memories = recall_memories(db,user_id=actor.user_id,session_id=s["session_id"])
        messages = [{"role":"system","content":SYSTEM},
                    {"role":"user","content":compact({"tenant_id":actor.tenant_id, "user_id":actor.user_id,
                        "request":s["request"],"retrieved_clauses":[(c.doc_id,c.section,c.text) for c in chunks]})}]
        append_pre_reply_recall(messages, memories)
        record_event(path,s["thread_id"],"run_started",{"thread_id":s["thread_id"]})
        return {"messages":messages,"status":"running","usages":[],"cost_cny":"0","steps":0,"trace":[],
                "raw_final_content":None,"invariants_passed":None,"retrieved_ids":[c.doc_id for c in chunks]}

    async def agent_reason_and_act(s):
        thread = s["thread_id"]
        messages = list(s["messages"])
        llm = llm_factory(s)
        llm.steps = s["steps"]
        llm.spent = Decimal(s["cost_cny"])
        offset = len(llm.billing_log)
        trace = list(s["trace"])
        calls = list(s.get("remaining_calls", []))

        def checkpoint(**changes):
            return dict(messages=messages, trace=trace, steps=llm.steps, cost_cny=str(llm.spent),
                        usages=s["usages"] + llm.billing_log[offset:], remaining_calls=calls,
                        unlocked=sorted(skills.unlocked), **changes)

        def propose(name, d):
            return {"pending_write":freeze_write(thread,name,d["policy_version_id"],d["args"])}

        async with Client(read_server) as client:
            skills = SkillSession(client,thread,(await client.list_tools()).tools,propose_write=propose)
            skills.unlocked.update(s.get("unlocked", []))
            while True:
                if not calls:
                    try:
                        response = await llm.complete(messages,list(META_TOOLS))
                    except BudgetExceeded as exc:
                        return checkpoint(**finish(s,"blocked","gate_blocked",{"code":"budget_exceeded","detail":str(exc)}))
                    message = response.choices[0].message
                    if not message.tool_calls:
                        return checkpoint(raw_final_content=message.content,
                                          **finish(s,"completed","run_completed",{"answer":message.content}))
                    calls = [c.model_dump(exclude_none=True) for c in message.tool_calls]
                    messages.append({"role":"assistant","content":message.content,"tool_calls":calls.copy()})
                call = calls.pop(0)
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"])
                except ValueError:
                    args = None
                result = await skills.call(name,args)
                entry = {"tool":name,"call_id":call["id"],"arguments":args}
                if isinstance(args,dict) and name == "invoke_mcp_tool":
                    entry["business_tool"] = args.get("tool_name")
                if "pending_write" in result:
                    trace.append({**entry,"ok":False,"phase":"proposed"})
                    return checkpoint(pending_write=result["pending_write"],status="proposed",write_call_id=call["id"])
                trace.append({**entry,"ok":result["ok"],**({"error":result["error"]} if not result["ok"] else {})})
                messages.append({"role":"tool","tool_call_id":call["id"],"content":compact(result)})

    def check(s, pending):
        try:
            with closing(connect(path)) as db:
                validate_write_precheck(db,pending,actor,s["as_of_date"])
        except ToolFailure as exc:
            return finish(s,"blocked","gate_blocked",{"code":exc.code})
        return {"pending_write":pending,"status":"waiting_approval"}

    def deterministic_policy_gate(s):
        return check(s,s["pending_write"])

    def hitl_approval_interrupt(s):
        pending = s["pending_write"]
        record_event(path,s["thread_id"],"approval_required",pending)
        approval = interrupt(pending)
        if approval["decision"]=="reject":
            return finish(s,"rejected","approval_rejected",{"idempotency_key":pending["idempotency_key"]})
        event = "approval_approved"
        if approval["decision"]=="edit":
            pending = freeze_write(s["thread_id"],pending["action_name"],pending["policy_version_id"],
                                   {**pending["args"],**approval["args"]})
            checked = check(s,pending)
            if checked["status"]=="blocked":
                return checked
            event = "approval_edited"
        record_event(path,s["thread_id"],event,pending)
        return {"status":"approved","pending_write":pending}

    async def transactional_commit_and_assert(s):
        def recheck(db, decision):
            validate_write_precheck(db,decision.model_dump(),actor,s["as_of_date"])
        server = create_server(path,identities,transport="stdio",precheck=recheck)
        async with Client(server) as client:
            try:
                result = await commit_approved(client,path,s["pending_write"])
            except ToolFailure as exc:
                if exc.code == "timeout":
                    raise TimeoutError("MCP commit timed out") from exc
                return finish(s,"blocked","gate_blocked",{"code":exc.code})
        audit = {**result,"idempotency_key":s["pending_write"]["idempotency_key"]}
        update = finish(s,"committed" if continue_after_commit else "completed","action_committed",audit)
        trace = [*s["trace"][:-1],{**s["trace"][-1],"ok":True,"phase":"committed",**audit}]
        payload = {"ok":True,"data":result["receipt"]}
        return {**update,"invariants_passed":True,"trace":trace,
                "messages":[*s["messages"],{"role":"tool","tool_call_id":s["write_call_id"],"content":compact(payload)}]}

    graph = StateGraph(RunState)
    for node in (pre_reply_recall, agent_reason_and_act, deterministic_policy_gate,
                 hitl_approval_interrupt, transactional_commit_and_assert):
        graph.add_node(node.__name__,node)
    graph.add_edge(START,"pre_reply_recall")
    graph.add_edge("pre_reply_recall","agent_reason_and_act")
    for node, status, target in [
        ("agent_reason_and_act","proposed","deterministic_policy_gate"),
        ("deterministic_policy_gate","waiting_approval","hitl_approval_interrupt"),
        ("hitl_approval_interrupt","approved","transactional_commit_and_assert"),
    ]:
        graph.add_conditional_edges(node, lambda s: s["status"], {
            status:target, "blocked":END, "completed":END, "rejected":END})
    graph.add_conditional_edges("transactional_commit_and_assert",lambda s:s["status"],
                                {"committed":"agent_reason_and_act","completed":END,"blocked":END})
    return graph.compile(checkpointer=saver)
