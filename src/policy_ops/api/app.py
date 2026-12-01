import asyncio
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated
from weakref import WeakValueDictionary

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from policy_ops.graph.state import Approval, RunRequest
from policy_ops.graph.workflow import build_graph
from policy_ops.mcp_server.auth_guard import AuthContext
from policy_ops.mcp_server.biz_db import connect


def create_app(business_path: Path, checkpoint_path: Path, *, actor: AuthContext, llm_factory):
    business_path, checkpoint_path = Path(business_path).resolve(), Path(checkpoint_path).resolve()
    if business_path == checkpoint_path:
        raise ValueError("checkpoints require a separate database")

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
            app.state.graph = build_graph(business_path,actor,llm_factory,saver)
            yield

    app = FastAPI(lifespan=lifespan)
    locks = WeakValueDictionary()

    def config(thread):
        if thread == "heartbeat":
            raise HTTPException(422,"reserved thread ID")
        return {"configurable":{"thread_id":thread}}

    async def snapshot(thread):
        state = await app.state.graph.aget_state(config(thread))
        if state.values and state.values["actor"] != actor.model_dump():
            raise HTTPException(404,"unknown thread")
        return state

    async def view(thread):
        state = await snapshot(thread)
        if not state.values:
            raise HTTPException(404,"unknown thread")
        def latest_event():
            with closing(connect(business_path)) as db:
                return db.execute("SELECT MAX(event_id) FROM sse_events WHERE thread_id=?", (thread,)).fetchone()[0]
        latest = await asyncio.to_thread(latest_event)
        return {"thread_id":thread,"status":state.values["status"],"latest_event_id":latest,
                **{k:state.values.get(k) for k in ("usages","cost_cny","steps","trace","raw_final_content",
                                                    "retrieved_ids","invariants_passed")},
                "pending_write":state.values.get("pending_write"),"result":state.values.get("result")}

    @app.post("/threads/{thread_id}/runs")
    async def start(thread_id: str, body: RunRequest):
        async with locks.setdefault(thread_id,asyncio.Lock()):
            if (await snapshot(thread_id)).values:
                raise HTTPException(409,"thread already started")
            await app.state.graph.ainvoke({**body.model_dump(mode="json"),"thread_id":thread_id,
                                          "actor":actor.model_dump(),"status":"running"},config(thread_id))
            return await view(thread_id)

    @app.post("/threads/{thread_id}/approval")
    async def approve(thread_id: str, body: Approval):
        async with locks.setdefault(thread_id,asyncio.Lock()):
            state = await snapshot(thread_id)
            if not state.values:
                raise HTTPException(404,"unknown thread")
            if state.interrupts:
                command = Command(resume=body.model_dump())
            elif state.next == ("transactional_commit_and_assert",) and body.decision=="approve":
                command = None  # Retry the already approved checkpoint after an ambiguous commit.
            else:
                raise HTTPException(409,"no pending approval")
            try:
                await app.state.graph.ainvoke(command,config(thread_id))
            except* TimeoutError as exc:
                raise HTTPException(503,"commit timed out; retry the approved write with approve") from exc
            return await view(thread_id)

    @app.get("/threads/{thread_id}")
    async def status(thread_id: str):
        return await view(thread_id)

    @app.get("/threads/{thread_id}/events")
    async def events(thread_id: str, last_event_id: Annotated[str,Header(pattern=r"^[0-9]*$")] = ""):
        if not (await snapshot(thread_id)).values:
            raise HTTPException(404,"unknown thread")

        def drain():
            with closing(connect(business_path)) as db:
                rows = db.execute("""SELECT event_id,event_type,payload_json FROM sse_events
                                     WHERE thread_id=? AND event_id>? ORDER BY event_id""",
                                  (thread_id, int(last_event_id or 0))).fetchall()
            return (f"id: {event_id}\nevent: {kind}\ndata: {payload}\n\n" for event_id, kind, payload in rows)
        return StreamingResponse(await asyncio.to_thread(drain), media_type="text/event-stream")

    return app
