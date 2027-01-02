#!/usr/bin/env python3
"""THE WIN AI V5: independent multi-source lottery archive synchronization.
No invented draws. Python 3.11+, standard library only.
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import tempfile
import urllib.request
import urllib.error
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / "data"
START = dt.date(2026, 1, 1)
GAMES = {"tw539": (39, 5, False), "hk6": (49, 6, True), "ca5": (39, 5, False)}
TZ = {"tw539": "Asia/Taipei", "hk6": "Asia/Hong_Kong", "ca5": "America/Los_Angeles"}
BLOCKED = set()


def now(game):
    return dt.datetime.now(ZoneInfo(TZ[game]))


def warning(game, message):
    print(f"::warning::{game}: {message}", flush=True)


def fetch(url):
    from urllib.parse import urlsplit
    host = urlsplit(url).netloc
    if host in BLOCKED:
        raise RuntimeError("source unavailable earlier in this run")
    req = urllib.request.Request(url, headers={
        "User-Agent": "THE-WIN-AI/5.0 historical-results sync",
        "Accept": "text/html,application/json,text/csv,*/*",
    })
    try:
        with urllib.request.urlopen(req, timeout=18) as r:
            return r.read().decode("utf-8-sig")
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            BLOCKED.add(host)
        raise


def nums(raw):
    if isinstance(raw, (list, tuple)):
        return [int(x) for x in raw]
    s = str(raw).strip()
    if not re.fullmatch(r"[\d\s,，、-]+", s):
        raise ValueError("invalid number field")
    return [int(x) for x in re.findall(r"\d+", s)]


def record(no, date, balls, special=None):
    return {"draw_no": str(no), "draw_date": str(date), "numbers": balls, "special": special}


def validate(game, row, *, existing=False):
    m, k, extra = GAMES[game]
    day = dt.date.fromisoformat(str(row["draw_date"])[:10])
    if day > now(game).date() or (day < START and not existing):
        raise ValueError("draw date outside archive scope")
    no = str(row["draw_no"]).strip()
    balls = nums(row["numbers"])
    special = row.get("special")
    special = None if special in ("", None) else int(special)
    if not no or len(balls) != k or len(set(balls)) != k or not all(1 <= n <= m for n in balls):
        raise ValueError("invalid draw ID or ball numbers")
    if extra and (special is None or not 1 <= special <= m or special in balls):
        raise ValueError("invalid special ball")
    if not extra and special is not None:
        raise ValueError("unexpected special ball")
    if not existing:
        if game == "tw539" and not re.fullmatch(f"{day.year - 1911:03d}000[0-9]{{3}}", no):
            raise ValueError("539 issue does not match year")
        if game == "hk6" and not re.fullmatch(f"{day.year % 100:02d}/[0-9]{{3}}", no):
            raise ValueError("Mark Six issue does not match year")
        if game == "ca5":
            no = day.isoformat()
    return record(no, day.isoformat(), sorted(balls), special)


class HTML(HTMLParser):
    """Visible text fragments + table cells, without script/style content."""
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.bits, self.rows = [], []
        self._row = self._cell = None
        self._skip = 0
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template"):
            self._skip += 1
        if self._skip:
            return
        if tag == "tr":
            self._row = []
        if tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template"):
            self._skip = max(0, self._skip - 1)
        if self._skip:
            return
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join(self._cell))
            self._cell = None
        if tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._skip:
            return
        s = " ".join(data.split())
        if s:
            self.bits.append(s)
            if self._cell is not None:
                self._cell.append(s)


def five(s):
    a = nums(s)
    if len(a) == 1 and re.fullmatch(r"\d{10}", str(s).strip()):
        a = [int(x) for x in re.findall(r"\d{2}", str(s).strip())]
    if len(a) != 5:
        raise ValueError("not five balls")
    return a


def parse_tw_table(content):
    rows = []
    for c in HTML(content).rows:
        if len(c) < 3:
            continue
        no = re.fullmatch(r"(?:第\s*)?(\d{9})(?:\s*期)?", c[0])
        day = re.fullmatch(r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})(?:\s*[（(](?:週|星期)?[一二三四五六日][）)])?", c[1])
        if not no or not day:
            continue
        try:
            rows.append(record(no[1], dt.date(*map(int, day.groups())), five(c[2])))
        except ValueError:
            pass
    return rows


def parse_tw_recent(content):
    p = " ".join(HTML(content).bits)
    no = r"(\d{9})"
    day = r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})"
    ball = r"((?:\d{1,2}\s+){4}\d{1,2})(?!\d)"
    weekday = r"(?:\s*[（(]?(?:星期|週)?[一二三四五六日][）)]?)?"
    rows = parse_tw_table(content)
    patterns = [
        (no + r"\s+" + day + weekday + r"\s*(?:大小順序\s*[:：]\s*)?" + ball, "full"),
        (day + weekday + r"\s+" + no + r"\s+" + ball, "reverse"),
        (r"(\d{1,2})/(\d{1,2})\s*週[一二三四五六日]\s*" + no + r"\s+" + ball, "short"),
    ]
    for pattern, style in patterns:
        for m in re.finditer(pattern, p):
            try:
                if style == "full":
                    issue, y, mo, d, b = m.groups()
                elif style == "reverse":
                    y, mo, d, issue, b = m.groups()
                else:
                    mo, d, issue, b = m.groups()
                    y = int(issue[:3]) + 1911
                rows.append(record(issue, dt.date(int(y), int(mo), int(d)), five(b)))
            except ValueError:
                pass
    return rows


def parse_tw_api(content):
    obj = json.loads(content)
    items = obj.get("content", {}).get("daily539Res")
    if not isinstance(items, list):
        raise ValueError("unexpected Daily539Result response")
    rows = []
    for r in items:
        try:
            rows.append(record(r["period"], str(r["lotteryDate"])[:10], five(r["drawNumberSize"])))
        except (KeyError, ValueError, TypeError):
            continue
    return rows


def parse_hk_archive(content):
    b = HTML(content).bits
    rows = []
    for i, item in enumerate(b):
        if not re.fullmatch(r"\d{2}/\d{3}", item) or i + 8 >= len(b):
            continue
        if not re.fullmatch(r"\d{1,2}/\d{1,2}/20\d{2}", b[i+1]):
            continue
        try:
            day = dt.datetime.strptime(b[i+1], "%d/%m/%Y").date()
            n = [int(x) for x in b[i+2:i+9]]
            rows.append(record(item, day, n[:6], n[6]))
        except ValueError:
            continue
    return rows


def parse_hk_csv(content):
    reader = csv.DictReader(io.StringIO(content))
    required = {"draw_year", "draw_number_in_year", "draw_date", "status", "has_results", "extra_ball"} | {f"ball_{i}" for i in range(1, 7)}
    if not required.issubset(set(reader.fieldnames or [])):
        raise ValueError("unexpected Mark Six CSV columns")
    rows = []
    for r in reader:
        if str(r["status"]).lower() != "result" or r["has_results"] not in ("1", "true", "True"):
            continue
        try:
            year = int(r["draw_year"])
            day = dt.date.fromisoformat(r["draw_date"][:10])
            if day < START:
                continue
            rows.append(record(f"{year % 100:02d}/{int(r['draw_number_in_year']):03d}", day,
                               [int(r[f"ball_{i}"]) for i in range(1, 7)], int(r["extra_ball"])))
        except (ValueError, TypeError):
            continue
    return rows


MONTHS = {s.lower(): i for i, s in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
CA_DATE = re.compile(r"(?:[A-Za-z]{3}/)?([A-Za-z]{3})\s+(\d{1,2}),?\s+(20\d{2})", re.I)


def parse_ca_official(content):
    # Official past-results block: JAN 1, 2027, #12109, Winning Numbers, five balls.
    bits = HTML(content).bits
    rows = []
    for i, part in enumerate(bits):
        m = CA_DATE.fullmatch(part)
        if not m or m[1].lower() not in MONTHS:
            continue
        try:
            day = dt.date(int(m[3]), MONTHS[m[1].lower()], int(m[2]))
        except ValueError:
            continue
        tail = []
        for s in bits[i+1:i+35]:
            if CA_DATE.fullmatch(s):
                break
            tail.append(s)
        if not any(re.fullmatch(r"(?:Draw\s*)?#\s*\d+", s, re.I) for s in tail[:5]):
            continue
        for j, label in enumerate(tail):
            m2 = re.fullmatch(r"Winning numbers\s*[,：:]?\s*(.*)", label, re.I)
            if not m2:
                continue
            try:
                if m2[1]:
                    n = five(m2[1])
                elif len(tail) >= j+6 and all(re.fullmatch(r"\d{1,2}", x) for x in tail[j+1:j+6]):
                    n = [int(x) for x in tail[j+1:j+6]]
                else:
                    n = five(tail[j+1])
                rows.append(record(day, day, n))
                break
            except (ValueError, IndexError):
                continue
    return rows


def parse_ca_archive(content):
    bits = HTML(content).bits
    rows = []
    date_re = re.compile(r"20\d{2}-\d{2}-\d{2}")
    for i, item in enumerate(bits):
        if not date_re.fullmatch(item):
            continue
        tail = []
        for p in bits[i+1:i+9]:
            if date_re.fullmatch(p):
                break
            tail.append(p)
        m = re.search(r"(?<![\d,])\d{1,2}(?:\s*[,，]\s*\d{1,2}){4}(?![\d,])", " ".join(tail))
        if m:
            rows.append(record(item, item, five(m[0])))
    return rows


def parse_ca_daily(content, day):
    # Published lottery.net daily AMP page: dated Fantasy 5 heading, then five balls.
    bits = HTML(content).bits
    for i, p in enumerate(bits):
        if "Fantasy 5 Numbers for" not in p:
            continue
        s = day.strftime("%B") + f" {day.day}, {day.year}"
        if s.lower() not in p.lower():
            continue
        t = bits[i+1:i+6]
        if len(t) == 5 and all(re.fullmatch(r"\d{1,2}", x) for x in t):
            return [record(day, day, [int(x) for x in t])]
    return []


def parse_feed(content):
    try:
        obj = json.loads(content)
        rows = obj["draws"] if isinstance(obj, dict) else obj
    except json.JSONDecodeError:
        rows = list(csv.DictReader(io.StringIO(content)))
    if not isinstance(rows, list):
        raise ValueError("custom feed is not a list of draw records")
    return rows


def days(start, end):
    return (start + dt.timedelta(days=i) for i in range(max(0, (end-start).days + 1)))


def expected_end(game):
    t = now(game)
    # Audit after publication buffer; accept valid published same-day results earlier.
    cutoff = 21 if game == "tw539" else 19
    return t.date() if t.hour >= cutoff else t.date() - dt.timedelta(days=1)


class Sync:
    def __init__(self, game, existing):
        self.game = game
        self.by_no = {}
        self.by_date = {}
        self.added = 0
        self.sources = []
        self.conflicts = 0
        for raw in existing:
            v = validate(game, raw, existing=True)
            if v["draw_no"] in self.by_no or v["draw_date"] in self.by_date:
                raise ValueError("duplicate historical ID/date; refusing to overwrite existing file")
            self.by_no[v["draw_no"]] = raw
            self.by_date[v["draw_date"]] = raw

    def missing(self):
        if self.game == "hk6":
            return []
        return [d for d in days(START, expected_end(self.game))
                if (self.game == "ca5" or d.weekday() != 6) and d.isoformat() not in self.by_date]

    def months(self):
        t = now(self.game).date()
        return sorted({(d.year, d.month) for d in self.missing()} | {(t.year, t.month)}, reverse=True)

    def pull(self, name, url, parser):
        try:
            rows = parser(fetch(url))
            batch = {}
            rejected = 0
            for row in rows:
                try:
                    v = validate(self.game, row)
                except (ValueError, TypeError, KeyError):
                    rejected += 1
                    continue
                key = v["draw_date"]
                if key in batch and batch[key] != v:
                    warning(self.game, f"{name}: conflicting duplicate {key}; source batch skipped")
                    return False
                batch[key] = v
            if not batch:
                warning(self.game, f"{name}: no usable records (possibly no new draw yet)")
                return False
            added = 0
            for v in batch.values():
                old = self.by_no.get(v["draw_no"]) or self.by_date.get(v["draw_date"])
                if old is not None:
                    old_v = validate(self.game, old, existing=True)
                    if self.game == "ca5":
                        old_v["draw_no"] = old_v["draw_date"]
                    if old_v != v:
                        self.conflicts += 1
                        warning(self.game, f"{name}: conflicting {v['draw_date']}; existing/first source retained")
                    continue
                self.by_no[v["draw_no"]] = v
                self.by_date[v["draw_date"]] = v
                added += 1
            self.added += added
            self.sources.append(name)
            latest = max(batch)
            print(f"{self.game} {name}: {len(batch)} valid, +{added} new, {rejected} rejected, source latest {latest}", flush=True)
            return True
        except Exception as e:
            warning(self.game, f"{name}: {type(e).__name__}: {e}")
            return False

    def tw539(self):
        # New year + historical missing months; API denial never blocks fallback.
        for y, m in self.months():
            self.pull(f"official {y}-{m:02d}",
                      f"https://api.taiwanlottery.com/TLCAPIWeB/Lottery/Daily539Result?period&month={y}-{m:02d}&pageSize=31",
                      parse_tw_api)
            if "api.taiwanlottery.com" in BLOCKED:
                break
        current_year = now(self.game).year
        years = sorted({d.year for d in self.missing()} | {current_year, max(START.year, current_year-1)}, reverse=True)
        for y in years:
            board_ok = self.pull(f"lottoboard {y}", f"https://lottoboard.com/539/{y}/", parse_tw_table)
            if not board_ok or any(d.year == y for d in self.missing()):
                self.pull(f"novice {y}", f"https://lotto.novice.tw/game/daily539?p=1&y={y}", parse_tw_table)
        if self.missing() or not self.sources:
            for name, url in (
                ("gdf99", "https://gdf99.com/lottery/539/statistics"),
                ("h8", "https://w.h8.com.tw/web/daily539.jhtml?lang=zh-TW&rwd=1"),
                ("playsport", "https://playsport539.com/lottery/539/history/"),
            ):
                self.pull(name, url, parse_tw_recent)
                if not self.missing() and self.sources:
                    break

    def hk6(self):
        for y in range(now(self.game).year, START.year-1, -1):
            self.pull(f"lottery.hk {y}", f"https://lottery.hk/en/mark-six/results/{y}", parse_hk_archive)
        self.pull("HKJC Guru CSV", "https://samples.renavon.com/hkjc_marksix_results.csv", parse_hk_csv)
        if not self.sources or self.hk_gap_ids() or (not self.by_date or
                (now("hk6").date() - dt.date.fromisoformat(max(self.by_date))).days > 6):
            self.pull("lottery.hk recent", "https://lottery.hk/en/mark-six/results", parse_hk_archive)

    def hk_gap_ids(self):
        groups = {}
        for no in self.by_no:
            if re.fullmatch(r"\d{2}/\d{3}", no):
                y, i = map(int, no.split("/"))
                groups.setdefault(y, set()).add(i)
        return [f"{y:02d}/{i:03d}" for y, ids in groups.items()
                for i in range(1, max(ids)+1) if i not in ids]

    def ca5(self):
        self.pull("California official recent", "https://www.calottery.com/en/draw-games/fantasy-5?page=1", parse_ca_official)
        # Fetch official paginated history only if still missing a date within the recent half year.
        for p in range(2, 11):
            if not any(0 <= (now("ca5").date()-d).days <= 182 for d in self.missing()):
                break
            if not self.pull(f"California official page {p}", f"https://www.calottery.com/en/draw-games/fantasy-5?page={p}", parse_ca_official):
                break
        for y, m in self.months():
            self.pull(f"monthly archive {y}-{m:02d}",
                      f"https://lotterypredictor.com/california/fantasy5/results?resultsdate={y}-{m:02d}-01",
                      parse_ca_archive)
        # Bounded individual-day fallback; remaining older gaps are retried next run.
        for day in sorted(self.missing(), reverse=True)[:14]:
            url = "https://www.lottery.net/amp/california/fantasy-5/numbers/" + day.strftime("%m-%d-%Y")
            self.pull(f"lottery.net {day}", url, lambda c, d=day: parse_ca_daily(c, d))
            if "www.lottery.net" in BLOCKED:
                break

    def audit(self):
        missing = self.missing()
        if missing:
            warning(self.game, f"{len(missing)} expected dates absent (calendar check, not invented draws): " +
                    ", ".join(d.isoformat() for d in missing[:25]))
        if self.game == "hk6":
            gap = self.hk_gap_ids()
            if gap:
                warning(self.game, "missing issue IDs: " + ", ".join(gap[:30]))
            if not self.by_date or (now("hk6").date()-dt.date.fromisoformat(max(self.by_date))).days > 6:
                warning(self.game, "latest draw may be stale; check official draw schedule (not a daily draw)")
        if not self.sources:
            warning(self.game, "no usable source this run; existing records retained")
        return bool(self.sources) and not missing


def atomic_json(path, rows):
    # Same-directory temporary file + replace avoids truncating history on interruption.
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with f:
            json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    finally:
        if os.path.exists(f.name):
            os.unlink(f.name)


def update(game):
    path = ROOT / f"{game}.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not isinstance(existing, list):
        raise ValueError("existing archive is not a list; preserving file")
    sync = Sync(game, existing)
    override = os.getenv(game.upper() + "_FEED_URL", "").strip()
    if override:
        sync.pull("configured feed", override, parse_feed)
    try:
        getattr(sync, game)()
    except Exception as e:
        warning(game, f"source processing interrupted: {e}; saving valid additions")
    result = sorted(sync.by_no.values(), key=lambda r: (r["draw_date"], str(r["draw_no"])), reverse=True)
    if sync.added:
        atomic_json(path, result)
    complete = sync.audit()
    latest = max(sync.by_date, default="none")
    print(f"{game}: {len(result)} draws, +{sync.added} new, latest {latest}, {sync.conflicts} conflicts, "
          f"{len(sync.sources)} usable sources", flush=True)
    return complete


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    print("THE WIN AI V5 cross-year sync; each game saved independently", flush=True)
    all_ok = True
    for game in GAMES:
        try:
            ok = update(game)
        except Exception as e:
            warning(game, f"update failed: {e}; prior file retained")
            ok = False
        all_ok = all_ok and ok
    if not all_ok:
        warning("sync", "partial/incomplete run; inspect warnings. Valid additions are kept for GitHub commit.")
    # The existing workflow only commits if this step succeeds. Partial source failures
    # MUST NOT prevent publishing other games; no changes if there were no valid draws.
    # Opt-in strict mode is for workflows that save data with if: always().
    return 1 if not all_ok and os.getenv("STRICT_SYNC") == "1" else 0


if __name__ == "__main__":
    sys.exit(main())
