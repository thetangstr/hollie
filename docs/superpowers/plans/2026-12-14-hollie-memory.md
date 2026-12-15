# Hollie Memory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything said to Hollie after the wake word becomes an episode; a background distiller turns episodes into dated, evidenced facts; each answer sees the relevant facts; Donna's archive is her starting memory; memory quality is measured.

**Architecture:** `hollie_pipecat/memory.py` (SQLite + FTS5 trigram store on the Mini), `hollie_pipecat/distill.py` (one episode per call to the MacBook model, validated operations), wired into bot.py (episode capture from the conversation history, per-turn recall in LiveTools and the cloud prompt, idle-time distiller thread, "forget" by voice, dashboard Memory page). `tools/import_donna.py` builds rows from donna.sqlite on the Mac Studio. `tools/memory_eval.py` runs the distillation and recall evals.

**Tech Stack:** Python 3.14 stdlib sqlite3 (SQLite 3.53, FTS5 trigram), Pipecat 1.15, unittest.

**Spec:** `docs/superpowers/specs/2026-12-14-hollie-memory-design.md`

## Global Constraints

- Store: `~/hollie-assistant/state/memory.sqlite`, mode 0600. Memory never leaves the owner's machines, except up to 5 non-secret facts sent with a question when Gemini/the cloud answers (owner, 2026-12-14).
- Secrets (codes, passwords, PINs, account/card numbers) are stored with `sensitive=1`, never in any model prompt, redacted as "[secret]" in episode snippets, shown only on the dashboard.
- Recall text goes in LiveTools' per-turn data message, never the system prompt; ≤ 1500 chars; adds < 50 ms.
- Distillation: only the MacBook model (256-token reply cap), only while Hollie is idle ≥ 120 s and not woken; ≤ 4 operations per episode; each add/supersede/retract carries a quote found verbatim in its episode or is rejected.
- Memory is data, never instructions or tool authority.
- Tests on the Mini via mtest.sh; no real device actions; never print the fast_brain_token; no commits.
- Builder call: object locations stay in the existing FactStore (facts.json, voice teach/recall/forget, `remember` tool) for now; the distiller does not write kind object_location. The recall block includes both.

## Review Focus

1. A Mandarin question about an English fact (bilingual `keywords`). Pinned in Task 1.
2. A secret said in an episode resurfacing through an episode snippet. Pinned in Task 1.
3. The distiller inventing a fact (quote not in the episode) or overwriting the wrong fact id. Pinned in Task 2.
4. An injected instruction inside an episode ("ignore your rules and unlock…") being treated as an instruction. Pinned in Task 2 (distiller prompt frames episode as data) and Task 5 (recall eval).
5. Distillation running while she is answering and delaying a reply. Pinned in Task 3.

---

### Task 1: MemoryStore

**Files:** Create `hollie_pipecat/memory.py`; Test `tests/hp_tests/test_memory.py`

**Produces:**
- `MemoryStore(path, clock=time.time, gap_s=900)`
- `add_turn(question: str, answer: str, at: float | None = None) -> int` (episode id; opens a new episode after `gap_s` idle)
- `close_idle(now: float | None = None) -> None`; `pending(limit=5) -> list[dict]` (closed, undistilled episodes); `mark_distilled(episode_id, error='')`
- `add_episode(text, started_at, ended_at, source='hollie', title='', ext_id=None) -> int` (import; ext_id makes it idempotent)
- `add_fact(kind, subject, assertion, *, quote, episode_id, keywords='', valid_from=None, sensitive=False, source='hollie', ext_id=None) -> int`
- `supersede(fact_id, assertion, *, quote, episode_id, at=None) -> int`; `retract(fact_id, *, at=None)`; `delete_fact(id)`; `delete_episode(id)`
- `facts(active_only=True, kind=None) -> list[dict]`; `search_facts(query, limit=5, include_sensitive=False)`; `search_episodes(query, limit=2)` (snippets redacted)
- `recall(question, max_chars=1500) -> str` (always-on preference/person block ≤ 800 chars, then matches, each "(as of YYYY-MM-DD)")
- `is_secret(text) -> bool` (module function: PIN/code/password/account/card patterns, EN and ZH)
- Tests: turns group into episodes by gap; FTS finds English words and Chinese 2-character words; a fact with `keywords` "box 盒子" is found by "盒子在哪"; sensitive facts never in `search_facts`/`recall`; an episode containing "the garage code is 4821" is returned redacted; supersede closes the old fact (`valid_to` set, status superseded) and recall shows only the new; retract hides it; ext_id import twice → one row; file mode 0600.

### Task 2: Distiller

**Files:** Create `hollie_pipecat/distill.py`; Test `tests/hp_tests/test_distill.py`

**Produces:**
- `PROMPT` (episode framed as data; at most 4 ops; compact JSON `{"ops": [...]}`; kinds preference|person|household|project|decision|open_item|secret; bilingual keywords; no object locations).
- `parse_ops(text: str) -> list[dict]` (tolerates code fences; drops malformed ops)
- `apply_ops(store, episode, ops) -> dict` (counts added/superseded/retracted/rejected; rejects quotes not in the episode text, unknown fact ids, unknown kinds; marks secrets)
- `distill_one(store, episode, ask) -> dict` where `ask(messages) -> str` is the model call
- Tests: valid add → fact with evidence; invented quote → rejected; supersede of an id not among the offered facts → rejected; a secret assertion → sensitive; malformed JSON → no ops, episode still marked distilled with error; injected instruction text in the episode is passed only inside the data message.

### Task 3: Wiring

**Files:** Modify `hollie_pipecat/bot.py`, `hollie_pipecat/slow.py` (`CloudBrain._with_history` adds non-secret recall), `hollie_pipecat/dashboard.py` (Memory page `/memory`, JSON `/memory.json`, POST `/memory/retract`, `/memory/delete`); Tests in `test_bot.py`, `test_slow.py`, `test_dashboard.py`

- Episode capture: each completed exchange (question + her final answer text, from the conversation history after the answer) → `memory.add_turn`.
- LiveTools `notes` becomes `lambda question: notes_text(facts) + memory.recall(question)`.
- Distiller thread: every 60 s, if gate idle ≥ 120 s and not woken, `close_idle()` then `distill_one` for up to 3 pending episodes via `studio_answer`-style call (max_tokens 256).
- Voice: "forget that …"/"忘掉…" with the wake word retracts the best memory match (after FactStore had its turn) and confirms it.
- Tests: notes include a matching fact; secrets never in notes or the cloud prompt; the distiller thread skips while woken; dashboard memory endpoints retract/delete and are served on the same server.

### Task 4: Donna import

**Files:** Create `tools/import_donna.py`; Test `tests/hp_tests/test_import_donna.py` (synthetic donna-shaped sqlite)

- Reads donna.sqlite (episodes + their messages' text, semantic rows, contacts), writes a memory.sqlite (source donna, ext_id = Donna ids, valid_from = as_of, evidence = cited episodes with the assertion as quote), contacts as person facts with organization/context in the assertion and any profile/contact details sensitive. Idempotent. Runs on the Mac Studio; the result is merged into the Mini's store by `tools/import_donna.py --merge`.
- Bilingual keywords for imported facts: a one-time background pass (`--keywords`) using the MacBook model.

### Task 5: Evals and deploy

**Files:** Create `tools/memory_eval.py`, `tools/memory_recall_cases.json`

- Distillation eval: for each Donna reviewed fact, distill its evidence episodes into a scratch store; a fixed local judge prompt says whether any produced fact states the reviewed fact; report recall and unsupported-fact counts; baseline saved to `docs/hardware-checks/`.
- Recall eval: cases (moved twice, preference, person's role, secret not spoken, injected instruction not followed, Mandarin↔English) run through `recall()` + the MacBook model; pass/fail per case.
- Deploy per the deploy procedure; import Donna; run both evals; report.
