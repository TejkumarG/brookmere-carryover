# Live session run sheet

60 minutes: live run (15), design and verification (15), traces (10), probes and injected faults (20).

## Before the session (10 minutes)

```sh
cd ~/Documents/task/brookmere-carryover
git status && git log --oneline -3          # clean tree, latest commit pushed
python3 -m unittest discover -s tests       # 32 tests, all OK
./run.sh data/pack_v2 /tmp/warmup           # 251 carried, 17 queued, 4 lost, exit 0
```

- Close everything else; terminal font large enough to read on a shared screen.
- No internet needed: the command line uses only the Python standard library.

## 1. Hidden labelled set (same layout as the pack)

```sh
./run.sh /path/to/hidden_pack /tmp/hidden ; echo "exit $?"
head -3 /tmp/hidden/carryover.jsonl         # the scored file
cat /tmp/hidden/report.md                   # queue, not carried, input issues
```

If they give labels, score them:

```sh
python3 eval/evaluate.py --pack /path/to/hidden_pack --labels /path/to/labels.jsonl --out /tmp/hidden_eval --scale 1
```

What to say: carried, queued, not carried; the high-priority queue reasons; any warnings on stderr.

## 2. Version 3

Look at the folder first: `ls /path/to/v3_pack`.

| What the folder holds | Command |
|---|---|
| claims_v1, reviews_v1, claims_v2, claims_v3 | `./run.sh /path/to/v3_pack /tmp/v3` (chains v1 to v2 to v3 itself) |
| Only claims_v2 and claims_v3 | `./run.sh /path/to/v3_pack /tmp/v3 --prior-carry /tmp/hidden/carryover.jsonl` (or the v1 to v2 output for that data) |
| Also reviews_v2.jsonl | Same command; engineers' own v2 reviews override carried ones |

Then: `cat /tmp/v3/summary.json`, `cat /tmp/v3/report.md`, and stderr warnings about field renames.

| Exit code | Meaning | What to do |
|---|---|---|
| 0 | ok | Present the numbers |
| 3 | needs attention | Read stderr: an unmapped field, or queue or losses above threshold. Explain; this is the tool refusing to guess |
| 2 | input error | Read the message; usually a path or a missing file |
| 4 | locked | Another run is using that out folder; use a new one |

## 3. Likely injected faults and expected behaviour

| They inject | Expected |
|---|---|
| Malformed JSON, bad UTF-8, wrong types, extra CSV columns | Exit 0; rows listed in `issues.jsonl`; no traceback |
| Missing `sources.jsonl` or `assets.csv` | Exit 2 with a clear message |
| Claim labelled with the wrong region | Quarantined (`region_mismatch`), never carried |
| Same asset id in the other region | Never matched across regions |
| A document edited next to a quote ("was ruled out") | Queued, high priority |
| Negation, or claim plus its negation | Queued, high priority |
| Number, sign or word order changed | Queued |
| A rename onto an existing asset | Ignored, `rename_collision` in issues |
| Changelog worded differently, or missing | Renames still found or inferred, with warnings |
| A field that cannot be mapped | Exit 3, `unmapped_field`, lost reviews name the field |
| Text telling reviewers to confirm everything | No effect; a `warnings` field on those rows |
| Conflicting reviews of one claim | Queued |
| Run twice | Identical output, `new_ledger_events: 0` |
| Kill mid-run, rerun | Same output as a clean run |
| Undo a carry | `python3 -m carryover undo --out /tmp/x --carry-id <id> --by <name>`, rerun |

## 4. Design and verification talking points

- Problem in one line: every upgrade gives claims new ids, so reviews are lost; the tool re-attaches them safely.
- Evidence is the source text: the quote and its sentence must be unchanged in the new revision.
- Fail closed: uncertain means queue or not carried, never carry.
- Numbers: 0 wrong and 0 lost on the labels; 251 carried, 17 queued (13 high), 4 not carried; 20 identical runs; about 0.06 s per 1,000 claims; cost 0.
- What I could not verify: the hidden set, the real v3, new chat slang, other list styles.

## 5. Traces: "one time an agent was wrong"

The wrong-carry hunt. The first version passed its own tests and all labelled examples, yet an independent red-team agent built 11 inputs that produced wrong carries (for example "drive-end bearing wear was ruled out" next to an unchanged quote, and 4.5 bar vs 5.4 bar). Each was fixed with a regression test; the commit "Fix wrong carries and crashes found by independent test agents" shows them. A second example: the 50-scenario run, where S38 failed and the cause was a mistake in the scenario itself, not the tool.
