"""Read local session logs at fixed byte snapshots; no profile or writes required.

Accounting adapted from logmetrics: one turn is one API response, Claude usage
is the maximum across response blocks, and Codex inclusive input is split.
"""
import argparse
import collections
import datetime as dt
import json
import math
import statistics
import sys
from pathlib import Path

TOKENS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
RATES = ("input_per_mtok", "cache_read_per_mtok", "cache_write_per_mtok", "output_per_mtok")


def instant(text):
    if not isinstance(text, str) or not text:
        return None
    try:
        value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value
    except ValueError:
        return None


def records(path, size, quality):
    with path.open("rb") as stream:
        while stream.tell() < size:
            line = stream.readline(size - stream.tell())
            try:
                record = json.loads(line)
                if isinstance(record, dict):
                    yield record
                else:
                    quality["non_object_records"] += 1
            except (ValueError, UnicodeDecodeError):
                quality["malformed_lines"] += 1


def normalized_usage(usage, vendor, quality):
    fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    if vendor == "codex":
        fields = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
    values = [usage.get(field, 0) or 0 for field in fields]
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("invalid usage")
    raw, read, write, output = map(int, values)
    if vendor == "codex":
        if read + write > raw:
            quality["cache_components_exceed_input"] += 1
            write = min(write, max(0, raw - read))
            read = min(read, raw)
        raw -= read + write
    return dict(zip(TOKENS, (raw, read, write, output)))


def new_session(vendor, sid, cwd=""):
    return dict(vendor=vendor, session_id=sid, cwd=cwd, usage={}, activity={}, seen=set())


def activity(session, key, timestamp):
    if instant(timestamp):
        session["activity"].setdefault(key, instant(timestamp))


def parse_claude(path, size, sessions, quality, owners, home):
    parts = path.relative_to(home / ".claude/projects").parts
    parent = parts[1] if "subagents" in parts else ""
    if "subagents" in parts and not path.name.startswith("agent-"):
        quality["non_transcript_jsonl_files"] += 1
        return
    sid = f"{parent}:{path.stem}" if parent else path.stem
    key = ("claude", sid)
    session = sessions.setdefault(key, new_session(*key))
    for index, record in enumerate(records(path, size, quality)):
        uid = record.get("uuid") or f"{path}:{index}"
        if record.get("uuid") and owners.setdefault(("uuid", uid), key) != key:
            quality["copied_history_records_skipped"] += 1
            continue
        message = record.get("message") or {}
        if not isinstance(message, dict):
            quality["malformed_records"] += 1
            continue
        kind = record.get("type")
        response = message.get("id") or uid
        if kind == "assistant" and owners.setdefault(("response", response), key) != key:
            quality["copied_response_ids_skipped"] += 1
            continue
        if uid in session["seen"]:
            quality["duplicate_record_uuids"] += 1
            continue
        session["seen"].add(uid)
        if not session["cwd"] and isinstance(record.get("cwd"), str):
            session["cwd"] = record["cwd"]
        timestamp = record.get("timestamp", "")
        if kind in ("user", "assistant"):
            activity(session, uid, timestamp)
        if kind != "assistant":
            continue
        if message.get("model") == "<synthetic>" or record.get("isApiErrorMessage"):
            quality["synthetic_assistant_records"] += 1
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        try:
            row = dict(timestamp=timestamp, model=message.get("model", ""), response_id=response,
                       **normalized_usage(usage, "claude", quality))
            row["_write_1h"] = normalized_usage(
                {"input_tokens": (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0)},
                "claude", quality)["input_tokens"]
        except (ValueError, TypeError, AttributeError):
            quality["malformed_records"] += 1
            continue
        if response in session["usage"]:
            quality["claude_repeated_response_blocks"] += 1
            old = session["usage"][response]
            for field in (*TOKENS, "_write_1h"):
                old[field] = max(old[field], row[field])
        else:
            session["usage"][response] = row


def parse_codex(path, size, sessions, quality):
    iterator = records(path, size, quality)
    meta = next((r.get("payload") for r in iterator if r.get("type") == "session_meta"), None)
    if not isinstance(meta, dict):
        quality["codex_files_without_metadata"] += 1
        return
    sid = meta.get("id") or meta.get("session_id") or path.stem
    source = meta.get("source", {})
    spawn = source.get("subagent", {}) if isinstance(source, dict) else {}
    parent = meta.get("parent_thread_id") or spawn.get("thread_spawn", {}).get("parent_thread_id")
    session = sessions.setdefault(("codex", sid), new_session("codex", sid, meta.get("cwd", "")))
    born = instant(meta.get("timestamp"))
    model, last_total, precise_since_counter, counter_index = "", None, False, 0
    for index, record in enumerate(iterator):
        timestamp = record.get("timestamp", "")
        payload = record.get("payload") or {}
        if not isinstance(payload, dict):
            quality["malformed_records"] += 1
            continue
        kind, subtype = record.get("type"), payload.get("type")
        if kind == "session_meta" or (parent and instant(timestamp) and born and instant(timestamp) < born):
            continue
        if payload.get("thread_id") and payload["thread_id"] != sid:
            quality["codex_foreign_thread_records"] += 1
            continue
        if kind == "turn_context":
            model = payload.get("model", model)
            if not session["cwd"]:
                session["cwd"] = payload.get("cwd", "")
        if kind == "event_msg" and subtype == "thread_settings_applied":
            model = payload.get("thread_settings", {}).get("model", model)
        response, usage = None, None
        if kind == "token_usage_record":
            response = payload.get("response_id") or f"record:{timestamp}:{index}"
            usage = payload.get("usage", {})
            precise_since_counter = True
        if kind == "event_msg" and subtype == "token_count":
            info = payload.get("info") or {}
            total = info.get("total_token_usage")
            if not isinstance(total, dict):
                continue
            changed = total != last_total
            if changed and not precise_since_counter:
                if last_total and total.get("input_tokens", 0) >= last_total.get("input_tokens", 0):
                    usage = {key: max(0, (value or 0) - (last_total.get(key, 0) or 0))
                             for key, value in total.items() if isinstance(value, (int, float))}
                else:
                    usage = info.get("last_token_usage") or total
                counter_index += 1
                response = f"counter:{timestamp}:{counter_index}"
            elif changed:
                quality["codex_mirrored_counters_skipped"] += 1
            else:
                quality["codex_unchanged_counters_skipped"] += 1
            last_total, precise_since_counter = total, False
        if response is not None:
            try:
                row = dict(timestamp=timestamp, model=model, response_id=response,
                           **normalized_usage(usage, "codex", quality))
            except (ValueError, TypeError, AttributeError):
                quality["malformed_records"] += 1
                continue
            if response in session["usage"]:
                quality["codex_duplicate_response_ids"] += 1
            else:
                session["usage"][response] = row
            activity(session, response, timestamp)
        if kind == "response_item" or kind == "event_msg" and subtype == "item_completed":
            activity(session, payload.get("id") or payload.get("call_id") or f"{timestamp}:{index}", timestamp)


def price_turn(row, prices):
    entry = prices.get(row["model"])
    if not isinstance(entry, dict):
        return None
    total = 0.0
    for field, key in zip(TOKENS, RATES):
        rate = entry.get(key)
        if row[field] and rate is None:
            return None
        total += row[field] * (rate or 0) / 1_000_000
    # Recorded one-hour writes cost twice the ordinary five-minute write rate.
    total += row.get("_write_1h", 0) * (entry.get("cache_write_per_mtok") or 0) / 1_000_000
    return total


def total_cost(turns):
    costs = [row["cost_usd"] for row in turns]
    return sum(costs) if all(cost is not None for cost in costs) else None


def finalize(session, prices):
    turns = sorted(session["usage"].values(), key=lambda row: instant(row["timestamp"]) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
    for row in turns:
        row["context_tokens"] = sum(row[field] for field in TOKENS[:3])
        if prices is not None:
            row["cost_usd"] = price_turn(row, prices)
    activities = sorted(set(session["activity"].values()))
    after_idle = set()
    for previous, current in zip(activities, activities[1:]):
        if (current - previous).total_seconds() > 300:
            row = next((row for row in turns if instant(row["timestamp"]) and instant(row["timestamp"]) >= current), None)
            if row:
                after_idle.add(row["response_id"])
    return dict(vendor=session["vendor"], turns=turns,
                peak=max((row["context_tokens"] for row in turns), default=0),
                cold_start=turns[0]["context_tokens"] if turns else 0,
                idle_writes=sum(row["cache_write_tokens"] for row in turns if row["response_id"] in after_idle))


def load_sessions(home, quality):
    files = []
    for vendor, base in (("claude", home / ".claude/projects"), ("codex", home / ".codex/sessions")):
        for path in base.rglob("*.jsonl"):
            stat = path.stat()
            files.append((vendor, path, stat.st_size, getattr(stat, "st_birthtime", stat.st_mtime)))
    quality["input_files"] = len(files)
    quality["snapshot_bytes"] = sum(size for _, _, size, _ in files)
    sessions, owners = {}, {}
    for vendor, path, size, _ in sorted(files, key=lambda item: (item[0], item[3], str(item[1]))):
        if vendor == "claude":
            parse_claude(path, size, sessions, quality, owners, home)
        else:
            parse_codex(path, size, sessions, quality)
    response_owners = {}
    for key, session in sessions.items():
        for response in list(session["usage"]):
            if response_owners.setdefault((session["vendor"], response), key) != key:
                del session["usage"][response]
                quality["copied_response_ids_skipped"] += 1
    return sessions.values()


def ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def build_report(home, since=None, project=None, prices=None, peak=400000, handoff_tokens=5000):
    quality = collections.Counter()
    sessions = [finalize(session, prices) for session in load_sessions(home, quality)
                if session["usage"] and (project is None or session["cwd"].startswith(project))
                and (since is None or any(time >= since for time in session["activity"].values()))]
    turns = [row for session in sessions for row in session["turns"]]
    totals = dict(sessions=len(sessions), api_responses=len(turns),
                  **{field: sum(row[field] for row in turns) for field in TOKENS})
    totals["total_tokens"] = sum(totals[field] for field in TOKENS)
    if prices is not None:
        totals["cost_usd"] = total_cost(turns)
    groups = collections.defaultdict(lambda: {"sessions": set(), "turns": []})
    for index, session in enumerate(sessions):
        for row in session["turns"]:
            group = groups[(session["vendor"], row["model"])]
            group["sessions"].add(index)
            group["turns"].append(row)
    models = []
    for (vendor, model), group in sorted(groups.items()):
        rows = group["turns"]
        result = dict(vendor=vendor, model=model, sessions=len(group["sessions"]), api_responses=len(rows),
                      **{field: sum(row[field] for row in rows) for field in TOKENS})
        if prices is not None:
            result["cost_usd"] = total_cost(rows)
        models.append(result)
    small = [session for session in sessions if session["peak"] < peak]
    large = [session for session in sessions if session["peak"] >= peak]
    def spend(rows):
        all_turns = [row for session in rows for row in session["turns"]]
        return total_cost(all_turns) if prices is not None else sum(row[field] for row in all_turns for field in TOKENS)
    small_spend, large_spend = spend(small), spend(large)
    small_mean = small_spend / len(small) if small and small_spend is not None else None
    large_mean = large_spend / len(large) if large and large_spend is not None else None
    cold = statistics.median(session["cold_start"] for session in sessions) if sessions else 0
    estimated = 0 if not large else None
    if large and small_mean is not None:
        estimated = 0
        for session in large:
            chunks = max(2, math.ceil(session["peak"] / peak))
            overhead = cold + handoff_tokens
            if prices is not None:
                model = next(row["model"] for row in session["turns"] if row["context_tokens"] >= peak)
                rate = prices.get(model, {}).get("input_per_mtok")
                if rate is None:
                    estimated = None
                    break
                overhead *= rate / 1_000_000
            estimated += chunks * small_mean + (chunks - 1) * overhead
    unit = "usd" if prices is not None else "tokens"
    return dict(totals=totals, models=models, cold_start_median_tokens=cold,
                peak=dict(threshold_tokens=peak, sessions=len(large), unit=unit, spend=large_spend,
                          spend_share=ratio(large_spend, spend(sessions))),
                cache_writes_after_idle=dict(idle_seconds=300, tokens=sum(s["idle_writes"] for s in sessions),
                                            share=ratio(sum(s["idle_writes"] for s in sessions), totals["cache_write_tokens"])),
                handoff=dict(unit=unit, handoff_tokens=handoff_tokens, under_sessions=len(small),
                             large_sessions=len(large), under_mean=small_mean, large_mean=large_mean,
                             estimated_split_spend=estimated,
                             estimated_saving=large_spend - estimated if large_spend is not None and estimated is not None else None,
                             assumptions="Peak approximates growth; max(2, ceil(peak/threshold)) chunks, each at the pooled under-threshold mean; each restart adds uncached cold-start median + handoff tokens at the crossing model's input rate; no other overhead."),
                quality=dict(sorted(quality.items())))


def text_report(data):
    def value(number):
        return "n/a" if number is None else f"{number:,.4f}" if isinstance(number, float) else f"{number:,}"
    def share(number):
        return "n/a" if number is None else f"{100 * number:.2f}%"
    totals = data["totals"]
    lines = [f"Session report: {totals['sessions']:,} sessions, {totals['api_responses']:,} API responses, {totals['total_tokens']:,} tokens."]
    money = "cost_usd" in totals
    if money:
        lines.append(f"Total cost (USD): {value(totals['cost_usd'])}; n/a means missing rates.")
    else:
        lines.append("No prices supplied; spend and handoff estimates use tokens, not money.")
    lines.append("Vendor/model | Sessions | API responses | Uncached input | Cache read | Cache write | Output" + (" | Cost (USD)" if money else ""))
    for row in data["models"]:
        fields = ("sessions", "api_responses", *TOKENS, *(("cost_usd",) if money else ()))
        lines.append(f"{row['vendor']}/{row['model'] or 'unknown'} | " + " | ".join(value(row[field]) for field in fields))
    peak, idle, handoff = data["peak"], data["cache_writes_after_idle"], data["handoff"]
    lines.extend([f"Cold-start median (first response context): {value(data['cold_start_median_tokens'])} tokens.",
                  f"Peak >= {peak['threshold_tokens']:,}: {peak['sessions']:,} sessions, {share(peak['spend_share'])} of spend ({peak['unit']}).",
                  f"Cache writes on first response after idle > 5 min: {idle['tokens']:,} tokens, {share(idle['share'])} of cache writes.",
                  f"Handoff ({handoff['unit']}): mean/session under threshold={value(handoff['under_mean'])} ({handoff['under_sessions']} sessions), at/above={value(handoff['large_mean'])} ({handoff['large_sessions']} sessions); estimated split spend={value(handoff['estimated_split_spend'])}, saving={value(handoff['estimated_saving'])}.",
                  "Assumptions: " + handoff["assumptions"],
                  "Quality: " + ", ".join(f"{key}={count:,}" for key, count in data["quality"].items())])
    return "\n".join(lines)


def load_prices(path):
    prices = json.loads(path.read_text())
    if not isinstance(prices, dict):
        raise ValueError("prices must map model ids to rate objects")
    usable = {}
    for model, entry in prices.items():
        if not isinstance(entry, dict):
            raise ValueError("prices must map model ids to rate objects")
        # An entry with a missing or invalid rate is unpriced, not fatal: its tokens still count.
        if all(key in entry and not isinstance(entry[key], bool) and isinstance(entry[key], (int, float))
               and math.isfinite(entry[key]) and entry[key] >= 0 for key in RATES):
            usable[model] = entry
    return usable


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", help="YYYY-MM-DD in UTC; retain whole sessions active since then")
    parser.add_argument("--project", help="session cwd path prefix")
    parser.add_argument("--prices", type=Path, help="JSON model-id to per-million-token rates")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--peak", type=int, default=400000)
    parser.add_argument("--handoff-tokens", type=int, default=5000)
    args = parser.parse_args(argv)
    if args.peak <= 0 or args.handoff_tokens < 0:
        parser.error("--peak must be positive and --handoff-tokens nonnegative")
    since = instant(args.since)
    if args.since and (since is None or since.date().isoformat() != args.since):
        parser.error("--since must be YYYY-MM-DD")
    try:
        prices = load_prices(args.prices) if args.prices else None
        project = str(Path(args.project).expanduser().absolute()) if args.project else None
        data = build_report(Path.home(), since, project, prices, args.peak, args.handoff_tokens)
        print(json.dumps(data, indent=2, allow_nan=False) if args.format == "json" else text_report(data))
        return 0
    except (OSError, ValueError) as error:
        print(f"agent-context-kit report: {error}", file=sys.stderr)
        return 2
