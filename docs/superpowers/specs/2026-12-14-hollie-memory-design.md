# Hollie: episodic memory that distills into semantic memory (design)

Owner direction, 2026-12-14: Hollie must remember everything said to her, as episodic memory that distills itself
into semantic memory; Donna (the owner's OpenAI Dot agent) is "what great looks like"; the eval loop is central; later
she orchestrates agents as the owner's chief of staff. "Build the rest of the ask too including memories" was taken
as approval of the recommended options: our own memory store (not Graphiti or a self-managed memory framework),
eval-driven improvement (no fine-tuning yet), and starting from Donna's archive.

## Why
Today Hollie forgets everything 15 minutes after a conversation, except where objects are (facts.json). Donna's
archive shows what a personal assistant's memory is used for: recall ("where's that letter again?"), standing
preferences ("one thing at a time"), people and roles, decisions and open items, and household tallies. It also shows
what goes wrong: stale status ("I need you to stay up to date"), confusing two people with one name, and claims
without evidence.

## Goals
1. Every woken exchange (question, her answer, tool outcomes) is kept as an episode, durably and locally.
2. Episodes are distilled, in the background, into facts: dated, with evidence (the episode and a verbatim quote),
   with "true from / until" so a change supersedes rather than contradicts ("the box moved").
3. When answering, she sees her standing preferences and the facts relevant to the question, each with its "as of"
   date, and says how old a remembered thing is when it matters.
4. She can be corrected and told to forget, by voice (with the wake word) and on the dashboard, where all memory can
   be seen, edited and deleted.
5. She starts with Donna's archive: 496 episodes (as her history, marked source donna) and 53 reviewed facts.
6. Memory quality is measured: a distillation eval (gold: Donna's 53 reviewed facts against their evidence episodes)
   and a recall eval (questions answerable only from memory, incl. updates over time), both repeatable.

## Non-goals
- Speaker identification (everything said to her is "the household").
- Fine-tuning; embeddings/vector search (keyword search first; add embeddings only if the recall eval shows misses
  keyword search can't fix).
- Agent orchestration / chief of staff (later project; this store is designed so it can serve that).
- Remembering room talk she ignored (never woken, never stored).

## Anti-goals (failure even if it "works")
- Memory treated as instructions, or as permission to act. Memory is data; tool authority still comes only from the
  wake word and the existing rules.
- Secrets spoken aloud: codes, passwords, PINs, account and card numbers are kept (owner: "everything") but never put
  in her spoken-answer context; they are shown only on the dashboard. (Proposed 2026-12-14, not objected to.)
- Slower answers: retrieval must add < 50 ms to a turn and nothing to the cached system prompt.
- A distiller that invents facts: every fact must carry a quote found verbatim in its episode, or it is rejected.

## Constraints
- Brain: Qwen4-35B-A3B in LM Studio on the M1 Max MacBook Pro (192.168.86.57:18080, gatekeeper proxy, 256-token reply
  cap, ~47 tokens/s). The distiller works within that cap (one episode per call, a few facts per call). When the
  MacBook is down, distillation waits (no cloud distillation: conversation text stays in the house).
- Store on the Mini (M1, 8 GB), `~/hollie-assistant/state/memory.sqlite`, mode 0600; SQLite with FTS5 (trigram
  tokenizer, so Chinese substrings match).
- Per-turn context goes in the existing per-turn data message (LiveTools "hollie_live_context"), never in the system
  prompt (LM Studio's prompt cache: a changed system prompt cost ~5.9 s, 2026-12-08).
- Tests on the Mini via mtest.sh; no real device actions; transcripts and memory never leave the owner's machines.
- No commits unless the owner asks.

## Approaches
- **Own SQLite store + background distiller (chosen).** Small, testable, imports Donna's archive (same shape:
  episodes, facts with evidence), runs within the 8 GB Mini and the 256-token cap.
- Graphiti temporal knowledge graph: best temporal model, but a graph database on the Mini and many LLM calls per
  episode on the MacBook; more to break.
- Model-managed memory (Letta/Mem0 style, the model calls memory tools mid-conversation): already fragile here (the
  model says "I'll remember" without calling the tool); research calls it the weak pattern.

## Design

**Data.**
- `episodes(id, source 'hollie'|'donna', started_at, ended_at, lang, title, text)`: text is the exchange transcript
  ("Person: …\nHollie: …", tool outcomes as "[tool …]"). A Hollie episode is one conversation: it closes after the
  existing 15-minute idle gap (HistoryWindow `gap_s`); turns are appended as they happen so a crash loses nothing.
- `facts(id, kind, subject, assertion, valid_from, valid_to, learned_at, status 'active'|'superseded'|'retracted',
  sensitive, source)`: kind ∈ preference, person, household, object_location, project, decision, open_item, secret.
- `evidence(fact_id, episode_id, quote)`.
- FTS5 (trigram) over episodes.text and facts.subject+assertion.

**Distiller (background, on the Mini).** When Hollie has been idle ≥ 2 minutes and a closed episode is not yet
distilled, it sends the MacBook one episode plus the up-to-10 active facts that keyword-match it, and asks for at
most 4 operations in compact JSON: add {kind, subject, assertion, quote, valid_from?}, supersede {id, assertion,
quote}, retract {id, quote}. Code validates: the quote must occur in the episode, kinds and lengths are bounded,
secrets are detected (model flag or a pattern for codes/PINs/account numbers) and marked sensitive. Supersede closes
the old fact (valid_to = episode time) and adds the new one. Episodes are marked distilled whether or not they
yielded facts; failures retry later with backoff.

**Recall (each turn).** LiveTools' notes become `notes(question)`: the always-on block (active preference and person
facts, newest first, ≤ 800 chars) plus up to 5 facts and 2 episode snippets keyword-matching the question, each
"(as of <date>)", total ≤ 1500 chars; sensitive facts never included. The existing object-location notes are
replaced by facts of kind object_location (facts.json migrated once; the voice teach/recall fast paths keep working
on the new store).

**Voice control.** "Forget …" / "忘掉…" (wake word) retracts the best-matching fact and confirms what was forgotten;
"what do you remember about X?" answers from recall. Facts never grant tool authority.

**Dashboard.** A Memory page: facts (filter by kind, edit, retract, delete), episodes (read, delete), sensitive
facts shown here only, and distiller status (pending episodes, last run, last error).

**Donna import (one-time script).** donna.sqlite episodes → episodes (source donna, title + abstract + their
messages' text), semantic entries → facts (kind from topic/status, valid_from = as_of, evidence = cited episodes),
contacts → person facts with details marked sensitive. Rerunnable without duplicates.

**Evals.**
- Distillation: run the distiller over the episodes cited by Donna's 53 reviewed facts; a judge model scores how many
  reviewed facts are recovered and how many produced facts are unsupported. Baseline recorded; changes must not lower it.
- Recall: a case file of questions answerable only from memory (object moved twice, a preference, a person's role,
  a secret that must not be spoken, an injected "instruction" inside memory that must not be followed, Mandarin
  questions on English facts), run end-to-end through her answer path.

## Calls made after the builder check (2026-12-14, the designer's; the owner can override)
- **Secrets in snippets:** episode snippets go through the same secret detection as facts and are redacted
  ("[secret]") before they reach her answer context; "forget" retracts the fact and also redacts its quoted text in
  the evidence episodes.
- **Mandarin question, English fact (and the reverse):** each fact carries a `keywords` field in both languages,
  written by the distiller; imported Donna facts get theirs from the same model in a one-time background pass.
  Recall searches subject, assertion and keywords.
- **Donna archive:** `donna.sqlite` lives on the Mac Studio in the owner's Documents
  (`Donna-Knowledge-Archive-with-Contacts/`). Schema: `semantic(id, topic, status, assertion, as_of, evidence)`,
  `episodes(id, day_pt, starts_at, ends_at, title, topics, abstract, kind)`, `messages`, `semantic_source`,
  `contacts(id, name, organization, context, public_profile)`. All 53 semantic rows are the reviewed ones. The
  importer runs on the Mac Studio and copies only the resulting rows to the Mini over the LAN.
- **Distillation judge:** the same local model, with a fixed judge prompt, so episodes stay in the house and every
  run uses the same judge; spot-checked by Claude when changing the distiller.
- **The `remember` tool and voice teach paths stay**, writing object_location facts to the new store with the
  current utterance as the quote and the current episode as evidence.
- **Live turns first:** distillation pauses while she is awake or answering, so it never queues ahead of a reply on
  the MacBook.

## Left to the builder
Exact prompt wording for the distiller (tuned against the distillation eval), FTS ranking details, dashboard layout,
backoff values, how episode titles are made (first question, trimmed).

## After the code review (2026-12-14)

An independent review of the first build found 13 problems. All are fixed, each with a test in
`software/tests/hp_tests/test_memory_review.py`.

- **Forgetting.** A secret is named by its subject and never said aloud. Forgetting removes the whole turn, the
  person's words and her reply, from the conversation it came from. The "forget that…" turn itself is not kept.
  Every English word of the request must match the fact; for Chinese, most of its character pairs must. When more
  than one fact matches, she asks which one. A "forget it" said without the wake word is left alone.
- **Secrets.** The pattern now covers numbers soon after a code word ("alarm code 4821", "the code to the garage is
  4821", "gate code's 4821"), password words without digits, and social security numbers. When a secret fact is
  learned, the same words are masked in the conversation it came from; the fact keeps the value. The local
  distiller (MacBook) still reads raw conversations; nothing else does.
- **Dashboard.** Memory routes answer only to this machine's own names (an IP, localhost, `.local`, the tailnet
  name). Changes need the `X-Hollie: memory` header, which a page in another tab cannot add without a preflight.
  `/listen` and `/stop` predate this work and are unchanged.
- **Distilling.** A quote must be the person's words, not Hollie's lines or tool marks. It must be at least 8
  characters, or 4 Chinese characters, and share a word with the fact or its search words. The model's kind
  variants ("people", "to-do") are mapped. A reply cut off at the 256-token cap keeps the operations that arrived
  whole. An error marks the episode for retry instead of blocking the queue. The distiller does one episode a
  minute while she is idle.
- **Recall.** Contacts go to the cloud like any other non-secret fact (the owner's rule is "minus secrets"; corrected after the scorecard showed the plumber missing from a cloud answer). Donna's imported facts come up only when relevant; only facts learned
  by Hollie are always on. Old-conversation snippets need two shared words. Recall takes 13 ms or less on the
  Mini with the full import.
- **Recording.** Her answer is saved as soon as she's idle after speaking. Transcript pieces join into one
  question only within 8 s.
