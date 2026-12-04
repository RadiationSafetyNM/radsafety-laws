#!/usr/bin/env python3
"""RASIS 방사선규제해석 SOS(원자력안전위원회 유권해석 사례, KINS 공개) → data/guides/sos/items.json.

목록 API 가 본문까지 준다(로그인 없음). 글마다 「간략설명 / 법령해석 / 관련규정」 세 토막으로 나눠 둔다.
챗봇은 이것을 답으로 다시 쓰지 않고 「관련 규제해석」 카드로 원문 그대로 보인다(_build_guide_chunks.py sos_rows).
네트워크가 안 되거나 응답이 이상하면 기존 사본을 그대로 둔다(종료 코드 0) — 주간 갱신이 이것 때문에 서지 않게.
"""
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
OUT = f'{ROOT}/data/guides/sos/items.json'
URL = 'https://rasis.kins.re.kr/rsp/nob/pii/selectIntrprtInstList.do'
PAGE = 'https://rasis.kins.re.kr/?SOS1=true'
HEADERS = {'content-type': 'application/x-www-form-urlencoded', 'x-requested-with': 'XMLHttpRequest',
           'referer': 'https://rasis.kins.re.kr/', 'user-agent': 'RadSafety-watch/1.0 (+https://radsafety.kr/kins)'}
HEADS = ('간략설명', '법령해석', '관련규정')
NEWLINE_BEFORE = re.compile(r'^(■|[-–·•※*○◦▶☞]|\[|\(?\d+[.)]|[①-⑳]|[가-하][.)]|<)')


def clean(raw):
    """HTML → 글. 문장 중간의 줄바꿈(편집기가 넣은 것)은 잇고, 목록·토막 머리 앞의 줄바꿈만 남긴다."""
    s = re.sub(r'<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>', '\n', raw or '')
    s = html.unescape(html.unescape(re.sub(r'<[^>]+>', '', s))).replace('\xa0', ' ')
    lines = [re.sub(r'[ \t]+', ' ', x).strip() for x in s.split('\n')]
    out = []
    for x in (l for l in lines if l):
        if out and not NEWLINE_BEFORE.match(x) and not out[-1].startswith('■'):
            out[-1] += ' ' + x
        else:
            out.append(x)
    return '\n'.join(out)


def sections(text):
    """'■ 간략설명' 같은 머리로 토막 낸다. 머리가 없는 글은 전부 법령해석으로 둔다."""
    parts, cur = {h: [] for h in HEADS}, None
    for line in text.split('\n'):
        m = re.match(r'^■\s*(간략\s?설명|법령\s?해석|관련\s?규정)\s*(.*)$', line)
        if m:
            cur = re.sub(r'\s', '', m.group(1))
            if m.group(2):
                parts[cur].append(m.group(2))
        else:
            parts[cur or '법령해석'].append(line)
    return {h: '\n'.join(v).strip() for h, v in parts.items()}


def main():
    try:
        body = urllib.parse.urlencode({'pageIndex': '1', 'pageSize': '500', 'menuNo': '70000011'}).encode()
        d = json.load(urllib.request.urlopen(urllib.request.Request(URL, body, headers=HEADERS), timeout=40))
        rows, n = d.get('faqList') or [], (d.get('pageInfo') or {}).get('rowCount')
        if len(rows) < 100 or (isinstance(n, int) and n != len(rows)):
            raise RuntimeError(f'응답 이상: rowCount={n}, rows={len(rows)}')
    except Exception as e:  # noqa: BLE001
        print(f'규제해석 SOS 동기 건너뜀(기존 사본 유지): {e}')
        return
    items = []
    for r in rows:
        if (r.get('oppbYn') or 'Y') != 'Y':
            continue
        sec = sections(clean(r.get('bdtxtCntn')))
        items.append({'mng_no': str(r.get('mngNo') or '').strip(), 'writ_no': str(r.get('writNo')), 'title': clean(r.get('writTitl')),
                      'published': str(r.get('opertnDt') or '').replace('/', '-'),
                      'category': ' · '.join(x for x in [(r.get('questtypcd') or '').strip()] if x),
                      'keywords': [x.strip() for x in (r.get('questtypcds'), r.get('questtypcds2'), r.get('questtypcds3')) if x and x.strip()],
                      'summary': sec['간략설명'], 'interpretation': sec['법령해석'], 'refs': sec['관련규정']})
    if any(not i['mng_no'] or not i['title'] or not (i['summary'] or i['interpretation']) for i in items):
        sys.exit('관리번호·제목·본문이 빈 글이 있음 — 사본을 덮어쓰지 않음')
    items.sort(key=lambda i: [int(x) if x.isdigit() else 0 for x in re.split(r'\D+', i['mng_no'])] + [i['writ_no']])
    new = json.dumps({'_doc': 'RASIS 방사선규제해석 SOS 사본(scripts/_sync_sos.py 가 만든다 — 손으로 고치지 않는다). 원자력안전위원회 유권해석 사례를 KINS 가 공개한 것.',
                      'url': PAGE, 'items': items}, ensure_ascii=False, indent=1) + '\n'
    old = open(OUT, encoding='utf-8').read() if os.path.exists(OUT) else ''
    if new != old:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        open(OUT, 'w', encoding='utf-8').write(new)
    print(f'규제해석 SOS {len(items)}건 · {"바뀜" if new != old else "변동 없음"}')


if __name__ == '__main__':
    main()
