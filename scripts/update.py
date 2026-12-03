#!/usr/bin/env python3
"""Synchronize lottery archives. Never synthesize missing draws."""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import urllib.request
import ssl
import time
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / 'data'
GAMES = {'tw539': (39, 5, False), 'hk6': (49, 6, True), 'ca5': (39, 5, False)}
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html,application/json,text/csv'})
    with urllib.request.urlopen(req, timeout=25) as response:
        return response.read().decode('utf-8-sig')


def validate(game, row):
    maximum, count, has_special = GAMES[game]
    date = str(row['draw_date'])[:10]
    day = dt.date.fromisoformat(date)
    if not dt.date(2026, 1, 1) <= day <= TODAY:
        raise ValueError('draw date out of range: ' + date)
    raw = row['numbers']
    numbers = [int(x) for x in (raw if isinstance(raw, list) else re.findall(r'\d+', str(raw)))]
    special = row.get('special')
    special = int(special) if special not in (None, '') else None
    if len(numbers) != count or len(set(numbers)) != count or not all(1 <= n <= maximum for n in numbers):
        raise ValueError('invalid draw numbers: ' + str(row))
    if has_special and (special is None or special in numbers or not 1 <= special <= maximum):
        raise ValueError('invalid special number')
    if not has_special and special is not None:
        raise ValueError('unexpected special number')
    return {'draw_no': str(row['draw_no']).strip(), 'draw_date': date,
            'numbers': sorted(numbers), 'special': special}


def parse_feed(content):
    try:
        obj = json.loads(content)
        return obj['draws'] if isinstance(obj, dict) else obj
    except json.JSONDecodeError:
        return list(csv.DictReader(io.StringIO(content)))


class TextBits(HTMLParser):
    def __init__(self):
        super().__init__()
        self.bits = []

    def handle_data(self, data):
        data = data.strip()
        if data:
            self.bits.append(data)


def ca_archive(content):
    parser = TextBits()
    parser.feed(content)
    bits = parser.bits
    rows = []
    for i, item in enumerate(bits):
        if not re.fullmatch(r'2026-\d{2}-\d{2}', item):
            continue
        near = ' '.join(bits[i + 1:i + 9])
        match = re.search(r'\b(\d{1,2})\s*[,ï¼]\s*(\d{1,2})\s*[,ï¼]\s*(\d{1,2})\s*[,ï¼]\s*(\d{1,2})\s*[,ï¼]\s*(\d{1,2})\b', near)
        if match:
            rows.append({'draw_no': item, 'draw_date': item,
                         'numbers': [int(n) for n in match.groups()], 'special': None})
    return rows



def ca_official_recent(content):
    """Parse dated Fantasy 5 results conservatively from official page text.

    Official HTML can change; never infer numbers without a dated, explicitly
    labelled five-number result. An unparseable page remains a warning.
    """
    parser = TextBits()
    parser.feed(content)
    bits = parser.bits
    months = {name.lower(): i for i, name in enumerate(
        ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug',
         'Sep', 'Oct', 'Nov', 'Dec'), 1)}
    date_pattern = re.compile(r'([A-Za-z]{3})\s+(\d{1,2}),?\s+(2026)')
    label_pattern = re.compile(r'(winning\s*numbers?|draw\s*results?)', re.I)
    rows = {}
    for i, token in enumerate(bits):
        match = date_pattern.fullmatch(token)
        if not match or match.group(1).lower() not in months:
            continue
        try:
            day = dt.date(2026, months[match.group(1).lower()], int(match.group(2)))
        except ValueError:
            continue
        # Stop at the next dated result to avoid combining two drawings.
        nearby = []
        for part in bits[i + 1:i + 35]:
            if date_pattern.fullmatch(part):
                break
            nearby.append(part)
        for j, part in enumerate(nearby):
            if not label_pattern.search(part):
                continue
            tail = nearby[j + 1:j + 12]
            nums = []
            for item in tail:
                # A comma/space-separated row or five individually rendered balls.
                if re.fullmatch(r'\s*(?:\d{1,2}[,\s-]+){4}\d{1,2}\s*', item):
                    nums = [int(x) for x in re.findall(r'\d+', item)]
                    break
                if re.fullmatch(r'\d{1,2}', item):
                    nums.append(int(item))
                    if len(nums) == 5:
                        break
                elif nums:
                    break
            if len(nums) == 5 and len(set(nums)) == 5 and all(1 <= n <= 39 for n in nums):
                date = day.isoformat()
                rows[date] = {'draw_no': date, 'draw_date': date,
                              'numbers': nums, 'special': None}
                break
    return list(rows.values())


def official_ca5_recent():
    url = 'https://www.calottery.com/en/draw-games/fantasy-5'
    last_error = None
    for attempt in range(3):
        try:
            rows = ca_official_recent(fetch(url))
            if not rows:
                raise ValueError('official page had no parseable Fantasy 5 draws')
            print('ca5 official: %d recent draws' % len(rows), flush=True)
            return rows
        except (OSError, ValueError) as error:
            last_error = error
            if attempt < 2:
                time.sleep(attempt + 1)
    print('WARNING ca5 official fallback unavailable: %s' % last_error, flush=True)
    return []


def hk_archive(content):
    parser = TextBits()
    parser.feed(content)
    bits = parser.bits
    rows = []
    for i, item in enumerate(bits):
        if not re.fullmatch(r'26/\d{3}', item):
            continue
        if i + 8 >= len(bits) or not re.fullmatch(r'\d{2}/\d{2}/2026', bits[i + 1]):
            continue
        try:
            nums = [int(n) for n in bits[i + 2:i + 9]]
            day = dt.datetime.strptime(bits[i + 1], '%d/%m/%Y').date().isoformat()
            rows.append({'draw_no': item, 'draw_date': day,
                         'numbers': nums[:6], 'special': nums[6]})
        except (ValueError, IndexError):
            continue
    return rows


def recent_539(content):
    import html
    plain = html.unescape(re.sub(r'<[^>]+>', ' ', content))
    plain = re.sub(r'\s+', ' ', plain)
    pattern = r'(\d{4}/\d{1,2}/\d{1,2})\s*(?:é±[ä¸äºä¸åäºå­æ¥])?\s*(115000\d{3})\s+((?:\d{1,2}\s+){4}\d{1,2})'
    rows = []
    for match in re.finditer(pattern, plain):
        try:
            rows.append(validate('tw539', {'draw_no': match.group(2),
                        'draw_date': match.group(1).replace('/', '-'), 'numbers': match.group(3)}))
        except ValueError:
            continue
    return rows


def official_tw539(months):
    """Query Taiwan Lottery's public Daily539Result endpoint month by month."""
    rows = []
    context = ssl.create_default_context()
    if hasattr(ssl, 'VERIFY_X509_STRICT'):
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    for month in months:
        url = ('https://api.taiwanlottery.com/TLCAPIWeB/Lottery/'
               'Daily539Result?period&month=2026-%02d&pageSize=31' % month)
        request = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
            'Accept': 'application/json'})
        last_error = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=20, context=context) as response:
                    payload = json.loads(response.read().decode('utf-8-sig'))
                break
            except (OSError, ValueError) as error:
                last_error = error
                if attempt < 2:
                    time.sleep(attempt + 1)
        else:
            raise RuntimeError('official 539 API month %02d: %s' % (month, last_error))
        content = payload.get('content') or {}
        monthly = content.get('daily539Res')
        if not isinstance(monthly, list):
            raise ValueError('official 539 API month %02d: unexpected response format' % month)
        if not monthly:
            if TODAY.year == 2026 and month == TODAY.month:
                print('tw539 month %02d: no draws yet; skipping current month' % month, flush=True)
                continue
            raise ValueError('official 539 API month %02d: no draw records' % month)
        for item in monthly:
            numbers = item.get('drawNumberSize')
            if isinstance(numbers, str):
                numbers = [int(n) for n in re.findall(r'\d+', numbers)]
            if not isinstance(numbers, list) or len(numbers) < 5:
                raise ValueError('unexpected official 539 numbers: %s' % item)
            rows.append({'draw_no': str(item['period']),
                         'draw_date': str(item['lotteryDate'])[:10],
                         'numbers': numbers[:5], 'special': None})
        print('tw539 month %02d: %d draws' % (month, len(monthly)), flush=True)
        time.sleep(0.3)
    return rows


def parse_539_table(content, style):
    parser = TextBits()
    parser.feed(content)
    plain = ' '.join(parser.bits)
    period = r'(115000\d{3})'
    date = r'(2026-\d{2}-\d{2})'
    nums = r'((?:\d{1,2}\s+){4}\d{1,2})(?!\d)'
    if style == 'history':
        pattern = r'(\d{1,2})/(\d{1,2})\s*週[一二三四五六日]\s*' + period + r'\s+' + nums
    elif style == 'h8':
        pattern = period + r'\s+' + date + r'\s*\(?星期[一二三四五六日]\)?\s*大小順序\s*[:：]\s*' + nums
    else:
        pattern = period + r'\s+' + date + r'\s+' + nums
    rows = {}
    for m in re.finditer(pattern, plain):
        try:
            if style == 'history':
                month, day, no, numbers = m.groups()
                date_value = dt.date(2026, int(month), int(day)).isoformat()
            else:
                no, date_value, numbers = m.groups()
            row = validate('tw539', dict(draw_no=no, draw_date=date_value, numbers=numbers))
            if no in rows and rows[no] != row:
                raise RuntimeError('conflicting source records: ' + no)
            rows[no] = row
        except ValueError:
            continue
    return list(rows.values())


def fallback_tw539():
    from bs4 import BeautifulSoup
    sources = [
        ('https://lottoboard.com/539/2026/', 'board'),
        ('https://lotto.novice.tw/game/daily539?p=1&y=2026', 'novice'),
    ]
    results = []
    for url, kind in sources:
        found = {}
        try:
            soup = BeautifulSoup(fetch(url), 'html.parser')
            for tr in soup.select('tr'):
                cells = [c.get_text(' ', strip=True) for c in tr.find_all('td', recursive=False)]
                if len(cells) < 3:
                    continue
                period = re.fullmatch(r'(?:第\s*)?(115000\d{3})(?:\s*期)?', cells[0])
                day = re.match(r'^(2026)[/-](\d{1,2})[/-](\d{1,2})(?:\s*[（(][一二三四五六日][）)])?$', cells[1])
                if not period or not day:
                    continue
                raw = cells[2]
                if not re.fullmatch(r'[\d\s,，]+', raw):
                    continue
                nums = re.findall(r'\d+', raw)
                if len(nums) == 1 and len(nums[0]) == 10:
                    nums = re.findall(r'\d{2}', nums[0])
                try:
                    row = validate('tw539', {'draw_no': period[1], 'draw_date': dt.date(*map(int, day.groups())).isoformat(), 'numbers': nums})
                except ValueError:
                    continue
                if row['draw_no'] in found and found[row['draw_no']] != row:
                    raise ValueError('conflicting duplicate period')
                found[row['draw_no']] = row
            if not found:
                raise ValueError('no parseable table rows')
            print('tw539 fallback %s: %d draws' % (kind, len(found)), flush=True)
        except Exception as error:
            print('WARNING tw539 fallback %s: %s' % (kind, error), flush=True)
            found = {}
        results.append(found)
    for name, url, style in [
        ('gdf99', 'https://gdf99.com/lottery/539/statistics', 'table'),
        ('h8', 'https://w.h8.com.tw/web/daily539.jhtml?lang=zh-TW&rwd=1', 'h8'),
        ('history', 'https://playsport539.com/lottery/539/history/', 'history'),
    ]:
        try:
            rows = parse_539_table(fetch(url), style)
            if not rows:
                raise ValueError('no parseable rows')
            results.append({r['draw_no']: r for r in rows})
            print('tw539 fallback %s: %d draws' % (name, len(rows)), flush=True)
        except Exception as error:
            print('WARNING tw539 fallback %s: %s' % (name, error), flush=True)
    merged = {}
    for source in results:
        for no, row in source.items():
            if no in merged and merged[no] != row:
                print('WARNING tw539 conflicting sources: %s; retaining first source' % no, flush=True)
            else:
                merged.setdefault(no, row)
    print('tw539 fallback: %d unique draws (single source accepted)' % len(merged), flush=True)
    return list(merged.values())


def sync_tw539():
    path = ROOT / 'tw539.json'
    existing = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    dates = {dt.date.fromisoformat(r['draw_date']) for r in existing}
    expected_end = TODAY if dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).hour >= 21 else TODAY - dt.timedelta(days=1)
    day = dt.date(2026, 1, 1)
    missing = set()
    while day <= expected_end and day.year == 2026:
        if day.weekday() != 6 and day not in dates:
            missing.add(day.month)
        day += dt.timedelta(days=1)
    months = sorted(missing | {TODAY.month}, reverse=True)
    rows = []
    for month in months:
        try:
            rows.extend(official_tw539([month]))
        except Exception as error:
            print('WARNING tw539 month %02d: %s' % (month, error), flush=True)
            if '403' in str(error):
                break
    by_period = {r['draw_no']: validate('tw539', r) for r in rows}
    available = dates | {dt.date.fromisoformat(r['draw_date']) for r in by_period.values()}
    if not rows or any((expected_end - dt.timedelta(days=i)).weekday() != 6 and (expected_end - dt.timedelta(days=i)).year == 2026 and (expected_end - dt.timedelta(days=i)) not in available for i in range(14)) or missing - {dt.date.fromisoformat(r['draw_date']).month for r in by_period.values()}:
        for r in fallback_tw539():
            by_period.setdefault(r['draw_no'], r)
    return list(by_period.values())


def fetch_rows(game):
    override = os.getenv(game.upper() + '_FEED_URL', '').strip()
    if override:
        return parse_feed(fetch(override))
    if game == 'ca5':
        rows = []
        ca_today = dt.datetime.now(ZoneInfo('America/Los_Angeles')).date()
        for month in range(1, ca_today.month + 1):
            url = 'https://lotterypredictor.com/california/fantasy5/results?resultsdate=2026-%02d-01' % month
            try:
                monthly = [r for r in ca_archive(fetch(url)) if int(r['draw_date'][5:7]) == month]
                if not monthly:
                    raise ValueError('no parseable Fantasy 5 results')
                print('ca5 month %02d: %d draws' % (month, len(monthly)), flush=True)
                rows.extend(monthly)
            except (OSError, ValueError) as error:
                print('WARNING ca5 archive month %02d: %s' % (month, error), flush=True)
        # Merge official recent draws; never fabricate missing draw results.
        official = official_ca5_recent()
        by_date = {r['draw_date']: r for r in rows}
        for r in official:
            if r['draw_date'] in by_date and sorted(r['numbers']) != sorted(by_date[r['draw_date']]['numbers']):
                print('WARNING ca5: official result conflicts with archive for %s; using official result for new dates only' % r['draw_date'], flush=True)
                continue
            by_date[r['draw_date']] = r
        if not by_date:
            raise ValueError('both Fantasy 5 sources unavailable')
        return list(by_date.values())
    if game == 'hk6':
        return hk_archive(fetch('https://lottery.hk/en/mark-six/results/2026'))
    return sync_tw539()


def update(game):
    path = ROOT / (game + '.json')
    existing = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    current = {r['draw_no']: validate(game, r) for r in existing}
    try:
        incoming = fetch_rows(game)
        if not incoming:
            raise ValueError('source returned no parseable results')
        additions = corrections = 0
        for row in incoming:
            new = validate(game, row)
            old = current.get(new['draw_no'])
            additions += old is None
            if old is not None and old != new:
                corrections += 1
                print('WARNING %s: conflicting record %s; keeping existing pending verification' % (game, new['draw_no']), flush=True)
                continue
            current[new['draw_no']] = new
        result = sorted(current.values(), key=lambda r: (r['draw_date'], r['draw_no']), reverse=True)
        if game == 'tw539':
            end = TODAY if dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).hour >= 21 else TODAY - dt.timedelta(days=1)
            dates539 = {dt.date.fromisoformat(r['draw_date']) for r in result}
            recent = [end - dt.timedelta(days=i) for i in range(14)]
            absent = [d.isoformat() for d in recent if d.year == 2026 and d.weekday() != 6 and d not in dates539]
            if absent:
                print('::warning::tw539 expected dates not yet covered: ' + ', '.join(absent), flush=True)
        if game == 'ca5':
            start = dt.date(2026, 1, 1)
            # California drawing happens in local Pacific time; do not require today's result yet.
            last = dt.datetime.now(ZoneInfo('America/Los_Angeles')).date() - dt.timedelta(days=1)
            dates = {dt.date.fromisoformat(r['draw_date']) for r in result}
            missing = [start + dt.timedelta(days=i) for i in range((last - start).days + 1)
                       if start + dt.timedelta(days=i) not in dates]
            if missing:
                print('WARNING ca5: %d dates not yet covered; first missing %s; saving available history' % (len(missing), missing[0]), flush=True)
        if result != existing:
            path.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
        print('%s: %d draws, +%d new, %d corrected' % (game, len(result), additions, corrections), flush=True)
        return True
    except Exception as error:
        print('%s: sync failed (%s); existing records retained' % (game, error), file=sys.stderr, flush=True)
        if game in ('tw539', 'hk6') and existing:
            print('WARNING %s: existing %d records retained; source requires repair' % (game, len(existing)), flush=True)
            return True
        return False


if __name__ == '__main__':
    ROOT.mkdir(parents=True, exist_ok=True)
    outcomes = {game: update(game) for game in GAMES}
    if not all(outcomes.values()):
        print('ERROR: one or more lottery sources failed; check log.', file=sys.stderr)
        sys.exit(1)
