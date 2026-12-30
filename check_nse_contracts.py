"""Compare NSE F&O contract snapshots before importing them into FinX."""

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from io import StringIO
from pathlib import Path


FUTURES = {"FUTSTK", "FUTIDX"}
OPTIONS = {"OPTSTK", "OPTIDX"}
EPOCH = date(1980, 1, 1)
IST = timezone(timedelta(hours=5, minutes=30))
LINE_END = re.compile(rb"\r\n|\n|\r")
BANNER_LETTERS = {
    "A": (" ## ", "#  #", "####", "#  #", "#  #"),
    "C": (" ###", "#   ", "#   ", "#   ", " ###"),
    "D": ("### ", "#  #", "#  #", "#  #", "### "),
    "E": ("####", "#   ", "### ", "#   ", "####"),
    "G": (" ###", "#   ", "# ##", "#  #", " ###"),
    "H": ("#  #", "#  #", "####", "#  #", "#  #"),
    "N": ("#  #", "## #", "# ##", "#  #", "#  #"),
    "O": (" ## ", "#  #", "#  #", "#  #", " ## "),
    "T": ("####", " ## ", " ## ", " ## ", " ## "),
    " ": ("    ", "    ", "    ", "    ", "    "),
}


@dataclass(frozen=True, slots=True)
class Contract:
    token: str
    line: int
    flag: str
    kind: str
    underlying: str
    symbol: str
    expiry: date | None
    lot: str
    tick: str

    @property
    def future(self):
        return self.kind in FUTURES and "NSETEST" not in self.underlying.upper()

    @property
    def future_key(self):
        return self.kind, self.underlying, self.expiry


@dataclass
class Snapshot:
    name: str
    size: int
    header: str
    endings: Counter
    last_line: int
    last_token: str
    last_fields: int
    last_eol: str
    records: dict
    issue_count: int
    issues: list


@dataclass(frozen=True)
class Comparison:
    changed: bool
    needs_review: bool
    summary: str
    futures_csv: bytes


@lru_cache(maxsize=1024)
def expiry_date(raw):
    if not raw.isascii() or not raw.isdigit() or int(raw) == 0:
        raise ValueError("expected a positive NSE expiry timestamp")
    return EPOCH + timedelta(days=int(raw) // 86400)


def load_snapshot(data, name):
    header = last_token = ""
    last_line = last_fields = issue_count = 0
    last_eol = "none"
    endings, records, issues = Counter(), {}, []

    def issue(line, message):
        nonlocal issue_count
        issue_count += 1
        if len(issues) < 10:
            issues.append(f"line {line}: {message}")

    def parse(line, payload, ending):
        nonlocal header, last_line, last_token, last_fields, last_eol
        if line == 1:
            payload = payload.removeprefix(b"\xef\xbb\xbf")
            if payload.startswith(b"NEATFO|"):
                header = payload.decode("ascii", errors="replace")
                if not re.fullmatch(rb"NEATFO\|[0-9.]+\|", payload):
                    issue(line, "unrecognized NEATFO header structure")
                return
        fields = payload.split(b"|")
        token_field = fields[0].strip()
        last_line, last_fields, last_eol = line, len(fields), ending
        last_token = token_field.decode("ascii", errors="replace")[:32]
        if len(fields) != 69 or not token_field.isdigit():
            issue(line, f"expected a numeric token and 69 fields, found {len(fields)} fields")
            return
        token = token_field.lstrip(b"0").decode("ascii") or "0"
        last_token = token
        if token in records:
            issue(line, f"duplicate token {token}, first seen on line {records[token].line}")
            return
        try:
            kind, underlying, raw_expiry, lot, tick, symbol, flag = (
                fields[i].decode("ascii").strip() for i in (2, 3, 6, 31, 32, 53, 68)
            )
            if flag == "N":
                if kind not in FUTURES | OPTIONS or not underlying or not symbol:
                    raise ValueError("active record has an unknown type or a blank symbol")
                expiry = expiry_date(raw_expiry)
            elif flag == "Y":
                expiry = None
            else:
                raise ValueError(f"unrecognized delete flag {flag!r}")
            records[token] = Contract(token, line, flag, kind, underlying, symbol, expiry, lot, tick)
        except (ValueError, OverflowError) as exc:
            issue(line, str(exc))

    start = 0
    line = 0
    eols = {b"\r\n": "CRLF", b"\r": "CR", b"\n": "LF"}
    for line, match in enumerate(LINE_END.finditer(data), 1):
        ending = eols[match[0]]
        endings[ending] += 1
        parse(line, data[start:match.start()], ending)
        start = match.end()
    if start < len(data):
        parse(line + 1, data[start:], "none")
    if not records:
        issue(1, "no valid token records found")
    return Snapshot(name, len(data), header, endings, last_line, last_token, last_fields,
                    last_eol, records, issue_count, issues)


def active(snapshot):
    return {token: row for token, row in snapshot.records.items() if row.flag == "N"}


def is_strict_prefix(shorter, longer):
    return len(shorter) < len(longer) and longer.startswith(shorter)


def future_changes(old, new, old_active, new_active):
    old_futures = {t: r for t, r in old_active.items() if r.future}
    new_futures = {t: r for t, r in new_active.items() if r.future}
    old_only, new_only = {}, {}
    changes = []
    old_months = {row.expiry.strftime("%Y-%m") for row in old_futures.values()}
    for token, row in old_futures.items():
        current = new_futures.get(token)
        if current is None or row.future_key != current.future_key:
            old_only[token] = row
        elif (row.symbol, row.lot, row.tick) != (current.symbol, current.lot, current.tick):
            changes.append(("FIELDS_CHANGED", row, current))
    for token, row in new_futures.items():
        if token not in old_futures or row.future_key != old_futures[token].future_key:
            new_only[token] = row
    old_by_key, new_by_key = defaultdict(list), defaultdict(list)
    for row in old_only.values():
        old_by_key[row.future_key].append(row)
    for row in new_only.values():
        new_by_key[row.future_key].append(row)
    paired_old, paired_new = set(), set()
    for key in old_by_key.keys() & new_by_key.keys():
        if len(old_by_key[key]) == len(new_by_key[key]) == 1:
            before, after = old_by_key[key][0], new_by_key[key][0]
            changes.append(("TOKEN_CHANGED", before, after))
            paired_old.add(before.token)
            paired_new.add(after.token)
    for token, row in old_only.items():
        if token in paired_old:
            continue
        current = new.records.get(token)
        if current is None:
            status = "ABSENT"
        elif current.flag == "Y":
            status = "DELETE_FLAG_Y"
        else:
            status = "TOKEN_REASSIGNED"
        changes.append((status, row, current))
    for token, row in new_only.items():
        if token not in paired_new:
            status = "ADDED_NEW_MONTH" if row.expiry.strftime("%Y-%m") not in old_months else "ADDED"
            changes.append((status, old.records.get(token), row))
    return changes, old_futures, new_futures


def futures_csv(changes):
    fields = ("token", "symbol", "kind", "underlying", "expiry", "lot", "tick", "flag", "line")
    with StringIO(newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["status", *(f"{side}_{field}" for side in ("old", "new") for field in fields)])
        for status, before, after in sorted(changes, key=lambda item: (
            (item[2] if item[0].startswith("ADDED") else item[1]).expiry,
            (item[2] if item[0].startswith("ADDED") else item[1]).symbol,
            item[0],
        )):
            writer.writerow([status, *(getattr(row, field, "") for row in (before, after) for field in fields)])
        return file.getvalue().encode("utf-8-sig")


def snapshot_summary(role, snapshot):
    counts = Counter(row.flag for row in snapshot.records.values())
    endings = ", ".join(f"{kind} {number:,}" for kind, number in sorted(snapshot.endings.items()))
    symbol = snapshot.records.get(snapshot.last_token)
    return [
        f"{role}: {snapshot.name} | {snapshot.size:,} bytes | {len(snapshot.records):,} valid tokens "
        f"| active {counts['N']:,} | deleted {counts['Y']:,} | integrity issues {snapshot.issue_count:,}",
        f"  Header: {snapshot.header or 'none'} | EOL: {endings or 'none'} | Last data line: "
        f"{snapshot.last_line:,}, token {snapshot.last_token or '-'}, "
        f"{symbol.symbol if symbol and symbol.symbol else '-'}, {snapshot.last_fields} fields, EOL {snapshot.last_eol}",
        *(f"  {issue}" for issue in snapshot.issues),
    ]


def change_banner(changed):
    label = "CHANGE DETECTED" if changed else "NO CHANGE"
    rows = zip(*(BANNER_LETTERS[letter] for letter in label))
    return [" ".join(row).rstrip() for row in rows] + ["", label]


def compare_snapshots(previous, current, *, previous_name, current_name, as_of,
                      reference=None, reference_name=None):
    """Compare uploaded bytes or local file contents and build both reports."""
    old = load_snapshot(previous, previous_name)
    new = load_snapshot(current, current_name)
    old_active, new_active = active(old), active(new)
    changes, old_futures, new_futures = future_changes(old, new, old_active, new_active)
    absent = old.records.keys() - new.records.keys()
    active_absent = [old_active[t] for t in absent if t in old_active]
    live_absent = Counter(row.kind for row in active_absent if row.expiry >= as_of)
    marked_deleted = Counter(old_active[t].kind for t in old_active.keys() & new.records.keys()
                             if new.records[t].flag == "Y")
    reviews = []
    if old.issue_count or new.issue_count:
        reviews.append("Resolve record integrity issues before trusting the comparison.")
    if live_absent:
        reviews.append(f"{sum(live_absent.values()):,} previous active contracts with expiry on or after "
                       f"{as_of} are physically absent: {dict(sorted(live_absent.items()))}.")
    reassigned = sum(status == "TOKEN_REASSIGNED" and before.expiry >= as_of
                     for status, before, _ in changes)
    if reassigned:
        reviews.append(f"{reassigned:,} futures with expiry on or after {as_of} lost their "
                       "previous token to a different contract.")
    if is_strict_prefix(current, previous):
        reviews.append(f"The current file is an exact prefix of the previous file and is "
                       f"{old.size - new.size:,} bytes shorter.")
    extra = []
    if reference is not None:
        reference_snapshot = load_snapshot(reference, reference_name)
        extra.extend(snapshot_summary("Reference", reference_snapshot))
        ref_absent = reference_snapshot.records.keys() - new.records.keys()
        missing_types = Counter(row.kind for t, row in active(reference_snapshot).items() if t in ref_absent)
        ref_deletions = sum(reference_snapshot.records[t].flag == "Y" for t in ref_absent)
        extra.append(f"Reference tokens absent from current: {len(ref_absent):,} "
                     f"(active by type {dict(sorted(missing_types.items()))}; deleted {ref_deletions:,}).")
        if reference_snapshot.issue_count:
            reviews.append("The reference has record integrity issues.")
        if is_strict_prefix(current, reference):
            reviews.append(f"The current file is an exact prefix of the reference and is "
                           f"{reference_snapshot.size - new.size:,} bytes shorter.")
        elif missing_types:
            reviews.append("The current file omits active tokens present in the reference. "
                           "Confirm the two downloads should cover the same market snapshot.")

    days_old = Counter((r.expiry, r.kind) for r in old_futures.values())
    days_new = Counter((r.expiry, r.kind) for r in new_futures.values())
    change_counts = Counter(status for status, _, _ in changes)
    changed = previous != current
    lines = [
        *change_banner(changed),
        "Import check: Needs review" if reviews else "Import check: No comparison alerts",
        *(f"- {item}" for item in reviews), "",
        *snapshot_summary("Previous", old), *snapshot_summary("Current", new), *extra, "",
        f"Previous tokens physically absent: {len(absent):,} (previous active {len(active_absent):,}).",
        f"Previous active tokens now flagged Y: {dict(sorted(marked_deleted.items()))}.",
        f"Futures changes: {dict(sorted(change_counts.items()))}.", "",
        "Active non-test futures by expiry and type",
        "Expiry       Type     Previous  Current",
        *(f"{expiry}   {kind:7}  {days_old[expiry, kind]:8,}  {days_new[expiry, kind]:7,}"
          for expiry, kind in sorted(days_old.keys() | days_new.keys())),
        "", "New futures by expiry in months absent from the previous file",
    ]
    new_months = Counter((row.expiry, row.kind) for status, _, row in changes
                         if status == "ADDED_NEW_MONTH")
    lines.extend(f"{expiry} {kind}: {count:,}" for (expiry, kind), count in sorted(new_months.items()))
    if not new_months:
        lines.append("None identified.")
    lines.extend(["", "A clean comparison cannot prove completeness without an independent "
                  "reference, expected counts, or a source checksum."])
    return Comparison(changed, bool(reviews), "\n".join(lines) + "\n", futures_csv(changes))


def run(args):
    comparison = compare_snapshots(
        args.previous.read_bytes(),
        args.current.read_bytes(),
        previous_name=args.previous.name,
        current_name=args.current.name,
        as_of=args.as_of,
        reference=args.reference.read_bytes() if args.reference else None,
        reference_name=args.reference.name if args.reference else None,
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "futures_changes.csv").write_bytes(comparison.futures_csv)
    (args.out / "summary.txt").write_text(comparison.summary, encoding="utf-8")
    print(comparison.summary)
    print(f"Reports: {args.out.resolve()}")
    return 1 if comparison.needs_review else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path, help="last trusted NSE snapshot")
    parser.add_argument("current", type=Path, help="candidate NSE snapshot")
    parser.add_argument("--reference", type=Path, help="optional trusted copy for the same session")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(IST).date(),
                        help="session date YYYY-MM-DD, defaults to today in IST")
    parser.add_argument("--out", type=Path, help="output folder, defaults to the candidate filename plus _check")
    args = parser.parse_args()
    if args.out is None:
        args.out = Path(f"{args.current.stem}_check")
    try:
        return run(args)
    except (OSError, csv.Error) as exc:
        print(f"Could not complete the comparison: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
