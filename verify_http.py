"""Real HTTP tests for five app modes; extra streaming/blocking/concurrent workflow cases."""
import json
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import requests
from sqlalchemy import delete, func, select
from app import app
from extensions.ext_database import db
from models.enums import ApiTokenType
from models.model import ApiToken, App, Message
from models.workflow import WorkflowRun, WorkflowNodeExecutionModel
from services.api_token_service import ApiTokenCache

logging.getLogger().setLevel(logging.WARNING)
TENANT = "5151a367-09dd-4721-9823-e1ce81949e06"
RUN = str(uuid4())
QUERY = "合成测试：两支笔，每支3元，合计多少元？只回答合计金额。"
with open("/tmp/agent365-five-modes.json", encoding="utf-8-sig") as handle:
    specs = json.load(handle)
keys = []
results = []
failed = False

def invoke(spec, key, label, streaming=True):
    workflow = spec["mode"] == "workflow"
    completion = spec["mode"] == "completion"
    endpoint = "/workflows/run" if workflow else ("/completion-messages" if completion else "/chat-messages")
    payload = {"inputs": {"query": QUERY} if workflow or completion else {}, "query": QUERY,
               "response_mode": "streaming" if streaming else "blocking", "user": "five-modes-" + RUN,
               "auto_generate_name": False}
    summary = {"run_id": RUN, "app_id": spec["app_id"], "agent_app_id": spec["agent_app_id"],
               "mode": spec["mode"], "case": label, "answer": "", "errors": [], "events": {}, "nodes": []}
    counts = Counter()
    with requests.post("http://nginx/sanhua/v1" + endpoint, headers={"Authorization": "Bearer " + key},
                       json=payload, stream=streaming, timeout=(10, 120)) as response:
        summary["http_status"] = response.status_code
        if response.status_code != 200:
            summary["errors"].append(response.json().get("code", "http_error"))
        elif streaming:
            for line in response.iter_lines():
                if not line.startswith(b"data: "):
                    continue
                event = json.loads(line[6:])
                kind = event.get("event", "unknown")
                counts[kind] += 1
                if kind in ("message", "agent_message"):
                    summary["answer"] += event.get("answer", "")
                if kind == "error":
                    summary["errors"].append(event.get("code", "unknown"))
                if kind == "node_finished":
                    data = event.get("data", {})
                    summary["nodes"].append({"node_id": data.get("node_id"), "status": data.get("status")})
                if kind == "workflow_finished":
                    data = event.get("data", {})
                    summary["workflow_status"] = data.get("status")
                    summary["workflow_outputs"] = data.get("outputs")
                    if workflow:
                        summary["answer"] = str((data.get("outputs") or {}).get("answer", ""))
                for field in ("conversation_id", "message_id", "workflow_run_id"):
                    if field in event:
                        summary[field] = event[field]
        else:
            data = response.json()
            summary["workflow_run_id"] = data.get("workflow_run_id")
            output = data.get("data", {})
            summary["workflow_status"] = output.get("status")
            summary["workflow_outputs"] = output.get("outputs")
            summary["answer"] = str((output.get("outputs") or {}).get("answer", ""))
    summary["events"] = dict(counts)
    summary["passed"] = summary["http_status"] == 200 and not summary["errors"] and "6" in summary["answer"]
    if workflow:
        summary["passed"] = summary["passed"] and summary.get("workflow_status") == "succeeded"
    return summary

with app.app_context():
    try:
        for spec in specs:
            target = db.session.scalar(select(App).where(App.id == spec["app_id"], App.tenant_id == TENANT))
            assert target and target.enable_api and target.mode == spec["mode"] and "Agent365" in target.description
            count = db.session.scalar(select(func.count(ApiToken.id)).where(
                ApiToken.app_id == target.id, ApiToken.type == ApiTokenType.APP))
            assert count < 10
            token = ApiToken(app_id=target.id, tenant_id=TENANT, type=ApiTokenType.APP,
                             token=ApiToken.generate_api_key("app-", 24))
            db.session.add(token)
            db.session.commit()
            keys.append((token.id, token.token))
            result = invoke(spec, token.token, "streaming")
            results.append(result)
            print("SAFE_FIVE_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True)
        workflow = next(spec for spec in specs if spec["mode"] == "workflow")
        workflow_key = keys[specs.index(workflow)][1]
        result = invoke(workflow, workflow_key, "blocking", False)
        results.append(result)
        print("SAFE_FIVE_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            concurrent = list(pool.map(lambda number: invoke(workflow, workflow_key, "concurrent-" + str(number)), [1, 2]))
        for result in concurrent:
            results.append(result)
            print("SAFE_FIVE_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True)
        db.session.expire_all()
        for result in results:
            if result.get("workflow_run_id"):
                saved = db.session.scalar(select(WorkflowRun).where(
                    WorkflowRun.id == result["workflow_run_id"], WorkflowRun.app_id == result["app_id"],
                    WorkflowRun.tenant_id == TENANT))
                result["saved"] = bool(saved and saved.status == "succeeded")
                nodes = db.session.scalars(select(WorkflowNodeExecutionModel).where(
                    WorkflowNodeExecutionModel.workflow_run_id == result["workflow_run_id"],
                    WorkflowNodeExecutionModel.app_id == result["app_id"],
                    WorkflowNodeExecutionModel.tenant_id == TENANT)).all()
                result["saved_nodes"] = [{"node_id": node.node_id, "status": str(node.status)} for node in nodes]
                if result["mode"] == "workflow":
                    result["saved"] = result["saved"] and {node.node_id for node in nodes} == {"start", "calculate", "review", "end"}
            elif result.get("message_id"):
                saved = db.session.scalar(select(Message).join(App, App.id == Message.app_id).where(
                    Message.id == result["message_id"], Message.app_id == result["app_id"], App.tenant_id == TENANT))
                result["saved"] = bool(saved and saved.answer and saved.status == "normal")
            else:
                result["saved"] = False
            result["passed"] = result["passed"] and result["saved"]
        failed = not all(result["passed"] for result in results)
    except Exception as exc:
        failed = True
        print("SAFE_FIVE_FAILURE=" + json.dumps({"type": type(exc).__name__}), flush=True)
    finally:
        for token_id, key in keys:
            ApiTokenCache.delete(key, ApiTokenType.APP)
            db.session.execute(delete(ApiToken).where(ApiToken.id == token_id, ApiToken.tenant_id == TENANT))
        db.session.commit()
        summary = {"run_id": RUN, "total": len(results), "passed": sum(result["passed"] for result in results),
                   "temporary_keys_removed": len(keys), "all_passed": len(results) == 8 and not failed,
                   "results": results}
        print("SAFE_FIVE_SUMMARY=" + json.dumps(summary, ensure_ascii=False), flush=True)
raise SystemExit(1 if failed else 0)
