"""Session-scoped retail skill discovery, loading and MCP dispatch."""
from copy import deepcopy
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from policy_ops.domain.models import WriteDecision
from policy_ops.knowledge.rag_pipeline import words


def meta_tool(name, description, **fields):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "required": list(fields), "additionalProperties": False,
                           "properties": {k: {"type": v} for k, v in fields.items()}}}}


META_TOOLS = (
    meta_tool("search_skills", "Find retail skills by business intent.", query="string"),
    meta_tool("load_skill", "Load one skill's procedure and business tool schemas.", skill_name="string"),
    meta_tool("invoke_mcp_tool", "Execute an unlocked business tool using its exact arguments.",
              tool_name="string", arguments="object"),
)

SYSTEM = ("Process a single retail work order already authorized by the identified customer. "
          "No further customer response is possible. Search by intent, load the matching skill, then invoke "
          "its tools to verify records and execute the compliant action now. Preserve order IDs including #. "
          "Batch independent lookups when possible. Use the supplied governing policy document ID. "
          'Report completed actions and any unsupported requests in one final JSON object {"answer":"...","policy_version_id":"..."} where "answer" is a non-empty plain-text string.')


def registry():
    skills = {}
    for path in sorted(Path(__file__).with_name("registry").glob("*/SKILL.md")):
        _, header, sop = path.read_text(encoding="utf-8").split("---", 2)
        skill = yaml.safe_load(header)
        skills[skill["name"]] = {**skill, "sop": sop.strip()}
    return skills


def model_schema(tool):
    schema = deepcopy(tool.input_schema)
    decision = schema["properties"].get("decision")
    if decision is not None:
        if "$ref" in decision:
            decision = schema["$defs"][decision["$ref"].split("/")[-1]]
        for field in ("thread_id", "action_name", "idempotency_key"):
            del decision["properties"][field]
            decision["required"].remove(field)
    return schema


def tool_definition(tool):
    return {"type":"function", "function":{"name":tool.name, "description":tool.description,
                                          "parameters":model_schema(tool)}}


async def dispatch(client, thread_id, name, arguments):
    if "decision" in arguments:
        d = arguments["decision"]
        key = WriteDecision.key_for(thread_id, name, d["policy_version_id"], d["args"])
        arguments = {**arguments, "decision": {**d, "thread_id":thread_id, "action_name":name, "idempotency_key":key}}
    result = await client.call_tool(name, arguments)
    return result.structured_content or {"ok": False, "error":[b.model_dump() for b in result.content]}


class SkillSession:
    def __init__(self, client, thread_id, catalog, *, propose_write=None):
        self.client = client
        self.thread_id = thread_id
        self.catalog = {t.name:t for t in catalog}
        self.skills = registry()
        self.unlocked = set()
        self.propose_write = propose_write

    def search_skills(self, query):
        terms = set(words(query))
        hits = []
        summaries = []
        for skill in self.skills.values():
            summary = {k:skill[k] for k in ("name","description","policy_topics")}
            text = " ".join([skill["name"], skill["description"], *skill["policy_topics"]])
            summaries.append(summary)
            score = len(terms.intersection(words(text)))
            if score:
                hits.append((score, summary))
        if not hits:
            return {"ok": True, "skills": summaries, "fallback": True}
        return {"ok": True, "skills":[s for _, s in sorted(hits, key=lambda hit:-hit[0])]}

    def load_skill(self, skill_name):
        if skill_name not in self.skills:
            return {"ok":False, "error":{"code":"unknown_skill"}}
        skill = self.skills[skill_name]
        tools = [tool_definition(self.catalog[name]) for name in skill["allowed_tools"]]
        self.unlocked.update(skill["allowed_tools"])
        return {"ok":True, "name":skill_name, "sop":skill["sop"], "tools":tools}

    async def invoke_mcp_tool(self, tool_name, arguments):
        if tool_name not in self.unlocked:
            return {"ok":False, "error":{"code":"tool_not_unlocked"}}
        schema = model_schema(self.catalog[tool_name])
        invalid = invalid_arguments({**schema, "additionalProperties": False}, arguments)
        if invalid:
            return invalid
        if self.propose_write and "decision" in schema["properties"]:
            return self.propose_write(tool_name, arguments["decision"])
        return await dispatch(self.client, self.thread_id, tool_name, arguments)

    async def call(self, name, args):
        schema = next((t["function"]["parameters"] for t in META_TOOLS if t["function"]["name"] == name), None)
        if schema is None:
            return {"ok":False, "error":{"code":"unknown_meta_tool"}}
        invalid = invalid_arguments(schema, args)
        if invalid:
            return invalid
        if name == "search_skills":
            return self.search_skills(**args)
        if name == "load_skill":
            return self.load_skill(**args)
        return await self.invoke_mcp_tool(**args)


def invalid_arguments(schema, args):
    error = next(Draft202012Validator(schema).iter_errors(args), None)
    if error is not None:
        return {"ok":False, "error":{"code":"invalid_arguments", "path":error.json_path, "detail":error.message}}
