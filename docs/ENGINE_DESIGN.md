# Kenya Case-Law Research Agent: Design and Documentation

A research aid for advocates. It searches a local corpus of Kenyan judgments, reads the relevant ones, and produces a research note that shows each authority's court, its binding or persuasive weight, and the exact passage relied on. Three human-in-the-loop (HITL) checkpoints are enforced in code.

> **Status:** reference implementation / prototype. It is a research aid, not legal advice. Every authority must be verified against the official report, and subsequent history (appeals, overruling, statutory amendment) must be checked by the advocate.

---

## 1. Contents

1. [What it does](#2-what-it-does)
2. [Architecture](#3-architecture)
3. [Setup and usage](#4-setup-and-usage)
4. [Corpus format](#5-corpus-format)
5. [The three checkpoints](#6-the-three-checkpoints)
6. [Design decisions](#7-design-decisions)
7. [Data flow and confidentiality](#8-data-flow-and-confidentiality)
8. [Audit log](#9-audit-log)
9. [Known limitations](#10-known-limitations)
10. [Testing](#11-testing)
11. [Extension points and roadmap](#12-extension-points-and-roadmap)

---

## 2. What it does

Input: a research question from an advocate, for example *"Is a director personally liable for company debts where the veil is alleged to have been used for fraud?"*

Output: a structured note with (1) the issues, (2) leading authorities highest court first, each marked binding or persuasive, (3) gaps and points of tension in the corpus, and (4) suggested next steps. A **citation audit** is appended, listing which citations were actually opened and approved in the session.

What it deliberately does **not** do: fetch from the internet, scrape Kenya Law, decide whether a case is still good law, or give legal advice.

---

## 3. Architecture

```
Advocate
   |  question
   v
[Checkpoint 1: OUTBOUND CHECK]  redact IDs/PINs/phones/emails -> advocate confirms exact text
   |  approved text only
   v
+-----------------------------  Agent loop (Claude, tool use)  ------------------------------+
|                                                                                            |
|   search_cases --> CaseSource (LocalCorpus) --> metadata + snippet + authority weight      |
|   read_case    --> full text, paged (15,000 chars/page), marks case as "opened"            |
|   save_authority                                                                           |
|        |-- must be opened?          (invariant: read before you cite)                      |
|        |-- quote verbatim in text?  (programmatic gate)                                     |
|        '-- [Checkpoint 2: AUTHORITY SIGN-OFF] advocate approves / denies + note            |
|                                                                                            |
|   loop continues on stop_reason == "tool_use", ends on "end_turn"                          |
+--------------------------------------------------------------------------------------------+
   |  final text
   v
[Checkpoint 3: CITATION AUDIT]  every neutral citation vs cases opened/approved this session
   |
   v
Research note + audit report            (all events -> research_audit.jsonl)
```

Package layout (`src/kenya_case_research/`):

| Module | Responsibility |
|---|---|
| `courts.py` | `COURT_LEVELS`, `authority_for()`: court code to name and binding/persuasive weight |
| `citations.py` | `CITATION_RE`, `cite_key()`, `norm_text()`: neutral-citation parsing and quote normalisation |
| `sources.py` | `Case`, `CaseSource` (Protocol), `LocalCorpus`: folder-of-`.txt` source with keyword search |
| `checkpoints.py` | `redact()`, `sanitize_query()`: Checkpoint 1 |
| `session.py` | `ResearchSession`: tool execution, Checkpoint 2 (sign-off) and Checkpoint 3 (citation audit) |
| `prompts.py` | Tool schemas and the system prompt |
| `agent.py` | `run()`: the agent loop (client and input function are injectable for tests) |
| `audit.py` | Append-only JSONL audit log |
| `config.py` | Model, paths and limits, read from environment variables at call time |
| `cli.py` | `kenya-research` command |

---

## 4. Setup and usage

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"                 # installs the package, anthropic and pytest
export ANTHROPIC_API_KEY=...
export CASE_CORPUS_DIR=./corpus         # folder of .txt judgments
kenya-research "Your research question"
# or: python -m kenya_case_research --corpus ./corpus "Your question"
```

Configuration (environment variables, read at call time):

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Required to call the model |
| `CASE_CORPUS_DIR` | `./corpus` | Folder of judgments (or use `--corpus`) |
| `KCR_MODEL` | `claude-sonnet-5-5` | Model name (or use `--model`) |
| `KCR_AUDIT_FILE` | `research_audit.jsonl` | Audit log path |

Python 3.10 or later is required. `anthropic` is imported lazily inside `run()`, so the helpers can be used and tested without it. Use as a library:

```python
from kenya_case_research import run, LocalCorpus
print(run("Your question", LocalCorpus("./corpus")))
```

## 5. Corpus format

One judgment per `.txt` file. The **neutral citation must appear in the first 3,000 characters** (or, failing that, anywhere in the file). The first non-empty line is used as the title.

```
Test Co Ltd v Sample Bank Ltd (Civil Appeal E1 of 2020)
[2021] KECA 100 (KLR)
...full judgment text...
```

Files without a recognisable neutral citation are skipped, and a message is printed at load time.

Recognised court codes carry a built-in weight: `KESC`, `KECA`, `KEHC`, `KEELC`, `KEELRC`. Any other `KE...` code loads but is labelled "Unrecognised court code, check status manually".

**Where the corpus comes from.** Kenya Law's site states that automated scraping, bulk extraction and AI-model training without a licensing agreement with the National Council for Law Reporting (NCLR) are prohibited. Populate the corpus only through channels you are entitled to use: manual downloads, a licensed KLR subscription, or an NCLR licensing agreement. If in doubt, ask NCLR.

---

## 6. The three checkpoints

### Checkpoint 1: Outbound check

**Purpose:** control what leaves the firm.
**Behaviour:** the question is scanned for KRA PINs, emails, Kenyan phone numbers (`07xx`, `01xx`, `+254...`) and 7 to 8 digit numbers (likely national ID numbers). Matches are replaced with `[KRA_PIN]`, `[EMAIL]`, `[PHONE]`, `[ID_NUMBER]`. The advocate sees the exact outgoing text and chooses **send / edit / cancel**. Editing re-runs the scan.
**Not covered:** names of clients and parties, and any narrative detail that could identify a matter. The screen says so explicitly. The advocate is the control for these.

### Checkpoint 2: Authority sign-off

**Purpose:** ensure no authority enters the note without being real, read, and approved.
**Sequence in `save_authority`:**

1. The case must have been opened with `read_case` this session.
2. The quoted passage must be at least 20 characters.
3. The quote must appear **verbatim** in the judgment text (after normalising whitespace, case and curly quotes). If not, the call is rejected and the model is told to re-read. No human time is spent.
4. The advocate sees the case, court, weight, proposition, quote, and relevance, then **approves or denies** and may add a note.
5. A denial is returned to the model as an error result instructing it not to rely on the authority.

### Checkpoint 3: Citation audit

**Purpose:** catch hallucinated or unreviewed citations in the final prose.
**Behaviour:** every neutral citation found in the final answer is classified:

| Status | Meaning |
|---|---|
| `VERIFIED` | Opened this session and approved by the advocate |
| `PARTIAL` | Opened but not approved. Check before relying |
| `UNVERIFIED` | Never opened this session. Possible hallucination |

`VERIFIED` means "the quote exists in the judgment and a human approved it". It does **not** mean "still good law".

---

## 7. Design decisions

Each entry gives the context, the decision, and the trade-offs.

### D1. Local corpus instead of scraping Kenya Law
- **Context:** the obvious design is to query Kenya Law live. Its site prohibits automated scraping, bulk extraction and AI training without an NCLR licence.
- **Decision:** read from a folder the firm controls, behind a `CaseSource` interface.
- **Consequences:** legally safer and gives the firm control over what is searchable. The cost is that someone must curate the corpus, and coverage is only as good as what is loaded. A licensed API can later implement `CaseSource` with no change to the agent.

### D2. Enforce gates in code, not in the prompt
- **Context:** a prompt saying "ask before saving" or "never invent citations" can be ignored or forgotten, especially on long tasks.
- **Decision:** the approval prompt, the read-before-save rule, the verbatim-quote check and the citation audit all run in Python between the model's request and any effect.
- **Consequences:** guarantees hold regardless of model behaviour. The prompt still states the rules, but only to improve behaviour, never as the safeguard.

### D3. Programmatic check before human check
- **Context:** advocates' time is the scarce resource.
- **Decision:** the verbatim-quote gate runs first, so fabricated or garbled quotes are bounced back to the model automatically. The advocate only reviews candidates whose quote is confirmed present.
- **Consequences:** fewer, higher-quality approvals. The check proves the quote exists, not that the proposition is a fair reading, so the human gate stays.

### D4. Court weight computed in code
- **Context:** whether a decision binds is a legal rule, and models can get it wrong or inconsistent.
- **Decision:** `COURT_LEVELS` is a lookup table keyed by the court code in the neutral citation. The weight is attached to every search and read result, and the prompt forbids the model from deciding it.
- **Consequences:** consistent and auditable. The table is simplified (for example, it does not model every exception or the position of tribunals and magistrates' courts), so a Kenyan advocate should review it and edit it as needed. Unknown codes fail closed to "check manually".

### D5. Read-before-cite invariant
- **Context:** search snippets are fragments. Stating a holding from a snippet is a common source of error.
- **Decision:** `save_authority` is rejected unless `read_case` was called for that case in the session.
- **Consequences:** more tokens per research task, in exchange for citations grounded in full text. Paging (15,000 characters per call) keeps individual results manageable.

### D6. Citation audit is set-based on this session's opened cases
- **Context:** we cannot verify a citation against the whole world, but we can verify it against what the agent demonstrably read.
- **Decision:** extract neutral citations from the final text and compare against `opened` and `saved`.
- **Consequences:** simple and reliable for neutral citations. It does not detect wrongly described holdings of a case that was opened, nor citations in other formats (see limitations).

### D7. Regex redaction plus human confirmation, not NER or full automation
- **Context:** the question is the main place client details appear. Automated name detection is unreliable for Kenyan names and would give false assurance.
- **Decision:** redact structured identifiers with regexes (cheap, predictable), always show the result, and require explicit confirmation.
- **Consequences:** the system is transparent about what it cannot detect. The regexes can over-match (a long case or reference number may look like an ID) or under-match. The human review is the real control.

### D8. Least privilege for tools
- **Context:** agents with write or network tools create larger failure modes.
- **Decision:** the model has no network, shell or file-write tools. The only stateful tool, `save_authority`, writes to in-memory session state and the local audit file.
- **Consequences:** a prompt-injected or confused model has very little it can do. Tool outputs are also labelled as data in the system prompt, so instructions embedded in a judgment should be ignored.

### D9. Fail closed on errors and unknowns
- **Decision:** unknown court codes are flagged, unreadable or uncited files are skipped with a message, tool exceptions are returned to the model as errors instead of crashing, and a denied authority is returned as an instruction not to rely on it.
- **Consequences:** problems are visible rather than silently ignored.

### D10. Agent loop controlled by `stop_reason`
- **Decision:** continue while `stop_reason == "tool_use"`, finish on `end_turn`. `MAX_TURNS = 25` exists only as a runaway backstop. Multiple `tool_use` blocks in one turn are all answered in a single user message.
- **Consequences:** the model decides when research is complete. Termination does not depend on parsing its text.

### D11. Keyword search first
- **Context:** the aim is a clear, testable prototype.
- **Decision:** simple term-frequency scoring with title and exact-phrase boosts. No vector database.
- **Consequences:** no extra dependencies, and results are explainable. Recall on conceptual queries ("piercing the veil" versus "lifting the corporate veil") is weaker. Embeddings or a proper index are the first upgrade (see roadmap).

### D12. Console prompts as the HITL surface
- **Decision:** `input()` for approvals, to keep the example runnable anywhere.
- **Consequences:** blocking and single-user. Production should use an asynchronous review flow: persist a pending request, notify the reviewer, resume on response, and **expire to deny**. Session state (`messages`, `opened`, `saved`) would need persisting so a paused task survives a restart.

### D13. Append-only JSONL audit log
- **Decision:** one JSON object per event, with a timestamp, written locally.
- **Consequences:** easy to inspect, ship and diff. It is not tamper-evident. See section 9 for handling.

### D14. Subsequent history is out of scope
- **Decision:** the tool does not claim to know whether a decision was appealed, overruled or superseded by legislation. The prompt requires this disclaimer, and the audit footer repeats it.
- **Consequences:** honest scope. This is the biggest gap relative to commercial citators, and the roadmap addresses it.

---

## 8. Data flow and confidentiality

What is sent to the AI service per session:

1. The confirmed, redacted research question.
2. Tool results: snippets and judgment text from your corpus.
3. The model's own earlier turns.

Implications:

- **Do not load privileged or client documents into the corpus.** The design assumes the corpus is public judgments. Client files need a different design and a separate risk assessment.
- **Advocate-client confidentiality and the Data Protection Act, 2019** are the relevant frameworks to consider. Questions to settle with your own advisers include: whether and how you must register as a data controller or processor; the rules on transferring personal data outside Kenya; the data-processing terms with your AI provider (including retention); and what your engagement letters say about third-party tools. I am not a lawyer, and this list is a starting point, not a compliance conclusion.
- Checkpoint 1 reduces exposure, but it does not remove it. It is a safeguard, not a legal control.
- Keep a written internal policy on when the tool may be used and on which matters.

---

## 9. Audit log

File: `research_audit.jsonl` (path set by `KCR_AUDIT_FILE`). Each line is a JSON object with a Unix timestamp `ts`.

| `event` | Fields | When |
|---|---|---|
| `outbound_approved` | `query_sent` | Advocate confirmed outgoing text |
| `outbound_cancelled` | | Advocate cancelled |
| `search` | `args`, `n_hits` | Model searched |
| `read` | `citation`, `offset` | Model read a judgment page |
| `quote_not_found` | `citation` | Verbatim check failed |
| `authority_approved` | `citation`, `note` | Advocate approved |
| `authority_denied` | `citation`, `note` | Advocate denied |
| `tool_error` | `tool`, `error` | Tool raised an exception |

Handling guidance: the log contains your redacted questions and the advocates' free-text notes, so treat it as **confidential firm material**. Restrict access, set a retention period, and back it up like other matter records. Note that it does not currently record the matter number, advocate identity or final output, so add those before relying on it as a formal record.

---

## 10. Known limitations

| Limitation | Effect | Mitigation |
|---|---|---|
| Only neutral citations of the form `[YYYY] KE?? n (KLR)` are parsed | Older decisions cited only as `[2014] eKLR` or a printed KLR reference are skipped at load and are invisible to the citation audit | Add a header line with an assigned neutral citation, or extend `CITATION_RE` and the key scheme |
| Citation audit checks neutral citations only | A hallucinated citation in another format would not be flagged | Extend the regex or require neutral citations in the prompt (already done) |
| Verbatim check is exact after normalisation | PDF artefacts (hyphenated line breaks, ellipses `...`) can cause false rejections | Clean text during ingestion |
| `VERIFIED` is not "good law" | A verified case may be overruled | Manual citator check |
| Keyword search | Weak conceptual recall | Upgrade search (roadmap) |
| Redaction is regex-based | Misses names and narrative identifiers; may over-redact numbers | Human confirmation (by design) |
| Court table is simplified | Edge cases of binding authority are not modelled | Advocate review; edit `COURT_LEVELS` |
| Single-user console | No concurrency or remote review | See roadmap |
| `.txt` only | PDFs need conversion | Add an ingestion step |
| Model output can still be wrong in reasoning | Verified quotes can be misapplied | Sign-off checkpoint and professional judgment |

---

## 11. Testing

```bash
pip install -e ".[dev]"
pytest
```

The suite runs offline. It uses **synthetic fixtures** in `tests/fixtures/corpus/` (clearly marked "not a real judgment") and a scripted fake model client, so no API key or network is needed. It covers:

- Citation parsing and quote normalisation; court-weight lookup including unknown codes.
- Corpus loading (files without a neutral citation are skipped), ranked search, and court and year filters.
- Redaction of PIN, email, phone (both formats) and ID number; the audit log stores only redacted text; edit and cancel paths.
- `save_authority`: rejected if the case was not read; a fabricated quote is rejected **without asking the human**; approve and deny paths.
- Citation audit statuses: `VERIFIED`, `PARTIAL`, `UNVERIFIED`.
- The full agent loop end to end with a scripted model, cancellation before any model call, an unexpected stop reason, and the max-turns backstop.

Suggested additions: paging across a multi-page judgment, redaction false-positive regressions, and an **evaluation set** of real research questions with known key authorities, scored by advocates for recall, wrong-holding errors and approval friction, before any pilot.

---

## 12. Extension points and roadmap

**Near term**
- Better ingestion: PDF to text, cleaning, a metadata sidecar (judge, parties, date, area of law), and support for `eKLR` style citations.
- Better retrieval: embeddings or BM25 index with court and date filters, and re-ranking.
- Add matter number, advocate ID and final output to the audit record.

**Medium term**
- Asynchronous review UI (web or Slack) with expiring requests that default to deny, plus persisted sessions.
- Batch approval mode: present all candidate authorities in one screen to reduce interruptions.
- Statute lookup (Acts in force) as a second `CaseSource`-style interface, with the same verbatim-quote check.
- Subsequent-history signals, if a licensed data source provides them.

**Production hardening**
- Role-based access, encryption at rest for the corpus and log, retention and deletion policy.
- Evaluation harness and monitoring of rejection rates (quote not found, authority denied) as quality signals.
- A written policy and data-processing review (section 8) before any pilot with client work.

**How to add a licensed source:** implement `search()` and `get()` from the `CaseSource` protocol, return `Case` objects with a neutral-citation `key`, and pass it to `run()`. Everything else, including the checkpoints, stays the same.
