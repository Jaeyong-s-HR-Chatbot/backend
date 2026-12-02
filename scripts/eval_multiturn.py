"""멀티턴 골든셋을 처음부터 끝까지 돌려 마지막 턴을 채점해요 (backend PR #51 멀티턴).

골든셋 형식은 RAG 레포 eval/golden/multiturn/multiturn_goldenset.json (팀 45문항)과
DB 레포 multiturn_testset.json (테스트 40문항). 문항마다 history(앞 턴) + question(이번 턴)이 있어요.

실행 방식
  pipeline  이 프로세스에서 run_pipeline을 불러요. 앞 턴 질문을 실제로 먼저 돌려 대화 상태(app/sessions 형식)를 만든 뒤
            마지막 질문을 채점해요 (--history replay, 기본). --history given 이면 골든셋의 앞 턴 답변 글을 그대로 써요.
  api       서버 /chat에 같은 thread_id로 앞 턴부터 차례로 보내요. 직원 계정 비밀번호는 EVAL_PASSWORD (기본 Test1234!)
  --baseline 을 붙이면 같은 문항을 앞 대화 없이(마지막 질문만) 한 번 더 돌려 비교해요.

채점 (마지막 턴만)
  후속 판별   depends_on_history와 state.followup이 같은지 (pipeline만)
  거절        expected_behavior가 refuse면 거절했는지, answer면 거절하지 않았는지
  근거 조문   gold_articles 중 하나가 답변 근거(citation)에 있는지 · gold_hang 조각 id가 근거에 있는지
  핵심 사실   key_facts 중 답변에 들어간 비율 (숫자는 값, 글은 공백 빼고 포함 여부 — eval_golden.py 규칙 채점과 같은 근사)
  본인 데이터 expected_hr 숫자 값이 답변에 있는지 (개인 데이터 문항)

예시
  python scripts/eval_multiturn.py pipeline --baseline
  python scripts/eval_multiturn.py pipeline --set ../RAG/eval/golden/multiturn/multiturn_goldenset.json --ids MT-6-01,MT-6-04
  python scripts/eval_multiturn.py api --url http://localhost:8000
"""
import argparse
import json
import os
import re
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from time import perf_counter

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent                      # RAG/, DB/ 레포가 옆에 있는 곳
DEFAULT_SETS = [REPO / "RAG" / "eval" / "golden" / "multiturn" / "multiturn_goldenset.json",
                REPO / "DB" / "multiturn_testset.json", REPO / "DB" / "eval" / "multiturn" / "multiturn_testset.json"]
DOCUMENTS = REPO / "DB" / "data" / "hang" / "documents.json"
PERSONAS = REPO / "DB" / "data" / "meta" / "golden_personas.json"
RUNS_DIR = BACKEND / "eval" / "multiturn" / "runs"
KEY_FACT_PASS = 0.8
NUM_TOL = 0.01
REFUSAL_HINTS = ("알려드릴 수 없", "찾지 못했", "확인되지 않", "인사팀에 문의", "인사팀에 확인")


# ───────────── 골든셋 ─────────────
def load_sets(paths: list[str] | None) -> list[dict]:
    files = [Path(p) for p in paths] if paths else [p for p in DEFAULT_SETS if p.exists()]
    seen, items = set(), []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        for it in data["items"]:
            if it["id"] not in seen:
                seen.add(it["id"])
                items.append({**it, "_set": f.stem})
    if not items:
        sys.exit("골든셋을 찾지 못했어요. --set 으로 경로를 주세요: " + ", ".join(map(str, DEFAULT_SETS)))
    return items


def personas() -> dict:
    if not PERSONAS.exists():
        return {}
    return {p["golden_persona"]: p for p in json.loads(PERSONAS.read_text(encoding="utf-8"))}


def doc_names() -> dict:
    if not DOCUMENTS.exists():
        return {}
    return {d["document_id"]: d["doc_name"] for d in json.loads(DOCUMENTS.read_text(encoding="utf-8"))}


def user_questions(it: dict) -> list[str]:
    return [h["content"] for h in it["history"] if h["role"] == "user"]


# ───────────── 채점 ─────────────
def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def numbers(text: str) -> list[float]:
    out = []
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text or ""):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def has_num(x: float, pool: list[float]) -> bool:
    return any(abs(x - y) <= max(NUM_TOL * abs(x), 1e-9) for y in pool)


def fact_in(fact: str, ans: str) -> bool:
    fn = [x for x in numbers(fact) if x >= 2]
    if fn:
        return all(has_num(x, numbers(ans)) for x in fn)
    return _norm(fact) in _norm(ans)


def article_keys(gold_articles: list[str], names: dict) -> list[str]:
    """'r03:제23조' → '취업규칙제23조' (근거 citation과 비교할 글)"""
    out = []
    for a in gold_articles:
        doc, _, art = a.partition(":")
        out.append(_norm(names.get(doc, doc) + art))
    return out


def score(it: dict, r: dict, names: dict) -> dict:
    ans = r.get("answer") or ""
    refused = r.get("kind") == "refused" or any(h in ans for h in REFUSAL_HINTS)
    s = {"behavior_ok": refused if it["expected_behavior"] == "refuse" else not refused}
    if r.get("followup") is not None:
        s["followup_ok"] = r["followup"] == it["depends_on_history"]
    gold_art = article_keys(it.get("gold_articles", {}).get("primary", []), names)
    cites = [_norm(c) for c in r.get("citations", [])]
    s["article_hit"] = any(any(c.startswith(g) for c in cites) for g in gold_art) if gold_art else None
    gold_hang = it.get("gold_hang", {}).get("primary", [])
    s["hang_hit"] = bool(set(gold_hang) & set(r.get("chunk_ids", []))) if gold_hang else None
    facts = [fact_in(f, ans) for f in it.get("key_facts", [])]
    s["fact_ratio"] = sum(facts) / len(facts) if facts else None
    s["facts_pass"] = (s["fact_ratio"] >= KEY_FACT_PASS) if facts else None
    hr_nums = [v for v in (it.get("expected_hr") or {}).values() if isinstance(v, (int, float))]
    s["hr_ok"] = all(has_num(float(v), numbers(ans)) for v in hr_nums) if hr_nums else None
    return s


def rate(rows: list[dict], key: str) -> str | None:
    vals = [r["score"][key] for r in rows if r["score"].get(key) is not None]
    return f"{sum(vals)}/{len(vals)} ({sum(vals) / len(vals):.2f})" if vals else None


def summarize(rows: list[dict]) -> dict:
    keys = ["followup_ok", "behavior_ok", "article_hit", "hang_hit", "facts_pass", "hr_ok"]
    out = {"전체": {k: rate(rows, k) for k in keys}}
    by_type = defaultdict(list)
    for r in rows:
        by_type[r["type"]].append(r)
    out["유형별"] = {t: {k: rate(rs, k) for k in ("behavior_ok", "article_hit", "facts_pass")} for t, rs in by_type.items()}
    out["후속 질문만"] = {k: rate([r for r in rows if r["depends"]], k) for k in keys}
    out["새 질문만"] = {k: rate([r for r in rows if not r["depends"]], k) for k in keys}
    out["오류"] = sum(1 for r in rows if r.get("error"))
    return out


# ───────────── 실행: pipeline ─────────────
def _backend():
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from app import config, sessions
    from app.graph import build
    return config, sessions, build


def _record(s: dict) -> dict:
    chunks = s.get("chunks", []) if s.get("kind") == "answer" else []
    return {"answer": s.get("answer", ""), "kind": s.get("kind"), "intent": s.get("intent"),
            "followup": s.get("followup"), "followup_reason": s.get("followup_reason"),
            "rewritten": s.get("question") if s.get("followup") else None,
            "tools_used": s.get("tools_used", []),
            "citations": [c.get("citation", "") for c in chunks], "chunk_ids": [c.get("id") for c in chunks]}


def run_pipeline_item(it: dict, emp: str, name: str, history_mode: str, baseline: bool, mods) -> dict:
    _, sessions, build = mods
    if baseline:                                # 앞 대화 없이 마지막 질문만 (후속 판별은 채점하지 않음)
        return {**_record(build.run_pipeline(emp, "employee", it["question"], name)), "followup": None}
    turns = []
    if history_mode == "given":                 # 골든셋 앞 턴 글을 그대로 (근거 조각은 없음)
        h = it["history"]
        turns = [{"question": h[i]["content"], "standalone": h[i]["content"], "answer": h[i + 1]["content"],
                  "kind": "answer", "refused": False, "sensitive": False, "cited": []}
                 for i in range(0, len(h) - 1, 2)]
    else:                                       # 앞 턴을 실제로 돌려 대화 상태를 만듦
        for q in user_questions(it):
            s = build.run_pipeline(emp, "employee", q, name, history=turns)
            turns.append(sessions.turn_from_state(s))
    return _record(build.run_pipeline(emp, "employee", it["question"], name, history=turns))


# ───────────── 실행: api ─────────────
class Api:
    def __init__(self, url: str, password: str):
        import httpx
        self.c, self.url, self.pw, self.tokens = httpx.Client(timeout=180), url.rstrip("/"), password, {}

    def token(self, login: str) -> str:
        if login not in self.tokens:
            r = self.c.post(f"{self.url}/auth/login", json={"username": login, "password": self.pw})
            r.raise_for_status()
            self.tokens[login] = r.json()["access_token"]
        return self.tokens[login]

    def chat(self, login: str, message: str, thread_id: str | None) -> dict:
        body = {"message": message} | ({"thread_id": thread_id} if thread_id else {})
        r = self.c.post(f"{self.url}/chat", json=body, headers={"Authorization": f"Bearer {self.token(login)}"})
        r.raise_for_status()
        return r.json()


def run_api_item(it: dict, login: str, baseline: bool, api: Api) -> dict:
    thread = None if baseline else uuid.uuid4().hex
    if not baseline:
        for q in user_questions(it):
            thread = api.chat(login, q, thread).get("thread_id") or thread
    r = api.chat(login, it["question"], thread)
    cites = r.get("citations") or []
    return {"answer": r.get("answer", ""), "kind": r.get("kind"), "followup": None,
            "citations": [c.get("title", "") for c in cites], "chunk_ids": [c.get("chunk_id") for c in cites if c.get("chunk_id")]}


# ───────────── main ─────────────
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["pipeline", "api"])
    ap.add_argument("--set", action="append", help="골든셋 json 경로 (여러 번 줄 수 있음). 없으면 옆 RAG·DB 레포에서 찾음")
    ap.add_argument("--ids", help="쉼표로 구분한 문항 id만")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--history", default="replay", choices=["replay", "given"], help="pipeline: 앞 턴 만드는 방법")
    ap.add_argument("--baseline", action="store_true", help="앞 대화 없이(마지막 질문만) 한 번 더 돌려 비교")
    ap.add_argument("--url", default="http://localhost:8000", help="api 모드 서버 주소")
    ap.add_argument("--user", help="api 모드에서 모든 문항을 이 계정으로 (기본: 문항 페르소나의 사번. 가짜 모드 서버면 E1584)")
    ap.add_argument("--name", help="결과 폴더 이름")
    a = ap.parse_args()

    items = load_sets(a.set)
    if a.ids:
        want = set(a.ids.split(","))
        items = [it for it in items if it["id"] in want]
    items = items[:a.limit] if a.limit else items
    names, ps = doc_names(), personas()
    mods = _backend() if a.mode == "pipeline" else None
    api = Api(a.url, os.getenv("EVAL_PASSWORD", "Test1234!")) if a.mode == "api" else None
    if mods:
        mods[1].clear()

    run = RUNS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{a.name or a.mode}"
    run.mkdir(parents=True, exist_ok=True)
    summary = {}
    for variant in (["multiturn", "baseline"] if a.baseline else ["multiturn"]):
        rows = []
        for n, it in enumerate(items, 1):
            p = ps.get(it.get("persona"), {})
            emp = it.get("emp_id") or p.get("emp_id", "E1584")
            t = perf_counter()
            try:
                if a.mode == "pipeline":
                    rec = run_pipeline_item(it, emp, p.get("name", ""), a.history, variant == "baseline", mods)
                else:
                    rec = run_api_item(it, a.user or emp, variant == "baseline", api)   # 로그인은 사번으로 (DB 모드)
                err = None
            except Exception as e:      # 한 문항 실패로 전체가 멈추지 않게
                rec, err = {"answer": "", "kind": "error", "citations": [], "chunk_ids": []}, f"{type(e).__name__}: {e}"[:300]
            row = {"id": it["id"], "set": it["_set"], "type": it["type"], "depends": it["depends_on_history"],
                   "question": it["question"], "ms": int((perf_counter() - t) * 1000), "error": err, **rec}
            row["score"] = score(it, row, names) if not err else {}     # 오류 문항은 채점하지 않고 '오류'로 셈
            rows.append(row)
            mark = "ERROR " + err if err else ("OK" if row["score"]["behavior_ok"] else "거절 판단 다름")
            print(f"[{variant} {n}/{len(items)}] {it['id']} {row['ms']}ms {mark}", flush=True)
            (run / f"{variant}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                                 encoding="utf-8")
        summary[variant] = summarize(rows)
    (run / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n" + json.dumps(summary, ensure_ascii=False, indent=1) + f"\n\n저장: {run}")


if __name__ == "__main__":
    main()
