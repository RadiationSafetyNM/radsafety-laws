#!/usr/bin/env python3
"""회원 앱(radsafety-pwa, 공개 저장소)의 수검 준비 항목 → data/guides/prep/items.json.

원본은 앱 저장소의 src/content/inspection_prep/*.md 하나뿐이다. 여기서는 운영 가지(main)를 읽어
제목·준비 서류·점검 주제만 추린 사본을 둔다(본문 「핵심점검사항」은 KINS 수검 가이드를 옮긴 글이라
챗봇에 이미 있는 수검 가이드 조각과 겹친다 — 넣지 않는다). 청크는 _build_guide_chunks.py 가 이 사본으로 만든다.
네트워크가 안 되면 기존 사본을 그대로 둔다(종료 코드 0) — 주간 갱신이 이것 때문에 서지 않게.
"""
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
OUT = f'{ROOT}/data/guides/prep/items.json'
REPO, BRANCH, DIR = 'ai4radmed/radsafety-pwa', 'main', 'src/content/inspection_prep'
PAGE = 'https://radsafety.kr/inspection-prep'
UA = {'user-agent': 'radsafety-laws-sync/1.0'}


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read().decode('utf-8')


def plain(s):
    s = re.sub(r'<[^>]+>', '', s)                       # 예시 문서 링크(HTML)
    s = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', s)      # 마크다운 링크
    s = re.sub(r'\(\s*[^()]*예시[^()]*\)|\(\s*\)', '', s)  # "(○○ 예시)" 링크 글자·빈 괄호
    return re.sub(r'\s+', ' ', s).replace('**', '').strip()


def parse(slug, text):
    m = re.match(r'^---\n(.*?)\n---\n(.*)$', text, re.S)
    if not m:
        raise ValueError(f'{slug}: 머리말(frontmatter) 없음')
    fm = dict(re.findall(r"^(\w+):\s*'?(.*?)'?\s*$", m.group(1), re.M))
    docs, topics = [], []
    for line in m.group(2).split('\n'):
        d = re.match(r'^- \[ \]\s+(.*)$', line)
        t = re.match(r'^(\d+)\.\s+(.*)$', line)          # 들여쓰지 않은 번호 줄 = 점검 주제 제목
        if d and plain(d.group(1)):
            docs.append(plain(d.group(1)))
        elif t and plain(t.group(2)):
            topics.append(plain(t.group(2)))
    return {'slug': slug, 'title': fm['title'], 'category': fm.get('category', ''), 'order': float(fm.get('order') or 0),
            'url': f'{PAGE}#checklist-{slug}', 'docs': docs, 'topics': topics}


def main():
    try:
        names = sorted(x['name'] for x in json.loads(get(f'https://api.github.com/repos/{REPO}/contents/{DIR}?ref={BRANCH}'))
                       if x['name'].endswith('.md'))
        items = [parse(n[:-3], get(f'https://raw.githubusercontent.com/{REPO}/{BRANCH}/{DIR}/{n}')) for n in names]
    except Exception as e:  # noqa: BLE001 — 네트워크·형식 문제 모두 기존 사본 유지
        print(f'수검 준비 항목 동기 건너뜀(기존 사본 유지): {e}')
        return
    if len(items) < 10:
        sys.exit(f'수검 준비 항목이 {len(items)}개뿐 — 사본을 덮어쓰지 않음')
    items.sort(key=lambda x: (x['order'], x['slug']))
    new = json.dumps({'_doc': 'radsafety-pwa main 의 수검 준비 항목 사본(scripts/_sync_prep_items.py 가 만든다 — 손으로 고치지 않는다)',
                      'repo': REPO, 'branch': BRANCH, 'items': items}, ensure_ascii=False, indent=2) + '\n'
    old = open(OUT, encoding='utf-8').read() if os.path.exists(OUT) else ''
    if new != old:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        open(OUT, 'w', encoding='utf-8').write(new)
    print(f'수검 준비 항목 {len(items)}개 · {"바뀜" if new != old else "변동 없음"}')


if __name__ == '__main__':
    main()
