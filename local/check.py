"""Run inside the local workspace container. Never print keys or cookie values."""
import os
import sys
import requests

session = requests.Session()
session.trust_env = False
pki = "/run/assistant-api-tls/"
session.verify = pki+"ca.crt"
session.cert = (pki+"tls.crt", pki+"tls.key")


def call(name, route, **kwargs):
    url = f"https://thesis-{name}.assistant.svc.cluster.local/{route}"
    response = session.request("POST" if "json" in kwargs else "GET", url, timeout=160, **kwargs)
    response.raise_for_status()
    return response


for name in ("api", "history", "bert", "mapper", "llm"):
    call(name, "healthz" if name in ("api","history") else "health")
    print(name, "ready over mTLS")
if sys.argv[1:] == ["health"]:
    sys.exit(0)


def infer(name, body):
    token = os.environ[name.upper()+"_API_TOKEN"]
    return call(name, "infer", headers={"X-API-Key": token}, json=body).json()


prompt = "Show the comments on Jira issue CAT-836"
date = "2028-01-01T07:25:00Z"
intent = infer("bert", {"text": prompt})["prediction"]
mapped = infer("mapper", {"intent":intent, "prompt":prompt, "ref_date":date})
answer = infer("llm", {"input":{"prompt":prompt, "ref_date":date, "intent":intent,
              "errors":{}, "api":{"response":[{"body":"The tests passed."}],
                                    "endpoint":"/jira/issues/comments:list","status_code":200}}})
if intent != "jira_context":
    sys.exit(f"Unexpected classifier result: {intent}")
if mapped.get("output_json") != {"operation":"comments", "arguments":["CAT-836"]}:
    sys.exit("Unexpected operation or issue key")
if not (answer.get("output") or "").strip():
    sys.exit("The language model returned no text")
print("BERT:", intent, "FLAN-T5:", mapped["output_json"], "Qwen:", answer["output"][:160])
print("All six services responded. The Qwen input was a local fixture.")
