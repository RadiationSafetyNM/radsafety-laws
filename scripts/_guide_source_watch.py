#!/usr/bin/env python3
"""챗봇에 넣은 KINS 간행물이 KINS 쪽에서 바뀌었는지 매일 대조해 관리자에게 알린다 (2026-12-03).

data/guide-sources.json(넣은 자료의 게시물 번호·파일 번호) ↔ RASIS 이용자지원간행물 목록(로그인 없는 목록 API).
알리는 경우:
  ① 파일 교체 — 넣은 자료의 첨부 파일 번호나 수정 시각이 달라졌다 → 다시 넣어야 한다
  ② 사라짐   — 넣은 자료가 목록에서 없어졌다 → 폐기된 자료인지 확인
  ③ 새 판 후보 — 넣은 자료와 제목이 거의 같은 새 글(개정3 등)
  ④ 새 자료   — 지켜보는 분류(의료/공급 등)에 새 글 → 넣을지 판단
  ⑤ 공지 첨부 — 공지사항 첨부로 넣은 자료(kind=notice)의 첨부파일이 바뀌거나 사라짐
같은 일을 두 번 알리지 않도록 알린 것을 data/guide-sources-state.json 에 적는다(워크플로가 커밋).
보내기만 한다. 다시 넣는 일(전사·대조)은 사람이 정한다. 회원에게는 가지 않는다.
env: TELEGRAM_BOT_TOKEN · TELEGRAM_CHAT_ID. 없으면 본문만 출력. --dry-run 은 보내지도 적지도 않는다.
"""
import json, os, re, sys, urllib.parse, urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SOURCES, STATE = f'{ROOT}/data/guide-sources.json', f'{ROOT}/data/guide-sources-state.json'
LIST_URL = 'https://rasis.kins.re.kr/adm/pim/selectPblcList.do'
NOTICE_FILES_URL = 'https://rasis.kins.re.kr/rsp/nob/pii/selectBlbordComtnfiledetailList.do'
NOTICE_BBS = 'BBSMSTR_000000000010'
HEADERS = {'content-type': 'application/x-www-form-urlencoded', 'x-requested-with': 'XMLHttpRequest',
           'referer': 'https://rasis.kins.re.kr/', 'user-agent': 'RadSafety-watch/1.0 (+https://radsafety.kr/kins)'}


def fetch_notice_files(ntt_id):
    """공지사항 글의 첨부파일 목록 → 저장 파일 이름들(정렬). 글이 없거나 첨부가 없으면 빈 목록."""
    body = urllib.parse.urlencode({'bbsId': NOTICE_BBS, 'nttId': ntt_id}).encode()
    d = json.load(urllib.request.urlopen(urllib.request.Request(NOTICE_FILES_URL, body, headers=HEADERS), timeout=30))
    if 'resultList' not in d:
        raise RuntimeError('KINS 공지 첨부 목록 응답 이상')
    return sorted(str(x.get('streFileNm') or '') for x in d['resultList'])


def compare_notices(src, files_of, state):
    """공지사항 첨부로 넣은 자료(kind=notice) 대조. files_of: ntt_id → 저장 파일 이름 목록. 순수 함수."""
    alerted, out = set(state.get('alerted', [])), []
    for it in src['items']:
        if it.get('kind') != 'notice':
            continue
        now = files_of(it['ntt_id'])
        if not now:
            key, line = f"ngone:{it['ntt_id']}", f"❓ 「{it['title']}」 — KINS 공지의 첨부파일이 사라졌습니다. 폐기된 자료인지 확인이 필요합니다."
        elif now != sorted(it['files']):
            key, line = f"nchanged:{it['ntt_id']}:{','.join(now)}", f"🔄 「{it['title']}」 — KINS 공지의 첨부파일이 바뀌었습니다. 챗봇 자료를 다시 넣어야 합니다."
        else:
            continue
        if key not in alerted:
            alerted.add(key)
            out.append(line)
    return out, sorted(alerted)


def fetch_list():
    body = urllib.parse.urlencode({'pageIndex': '1', 'pageSize': '500', 'prmDclrDivCd': 'RSP', 'searchTy': 'PBLC_TITL',
                                   'searchKeyword': '', 'pblcClNo': '', 'pblcClSn': ''}).encode()
    req = urllib.request.Request(LIST_URL, body, headers=HEADERS)
    d = json.load(urllib.request.urlopen(req, timeout=30))
    rows = d.get('pblcList') or []
    n = (d.get('pageInfo') or {}).get('rowCount')
    if not rows or (isinstance(n, int) and n != len(rows)):
        raise RuntimeError(f'KINS 간행물 목록 응답 이상: rowCount={n}, rows={len(rows)}')   # 잘린 응답으로 "사라짐"을 알리지 않는다
    return [r for r in rows if (r.get('delYn') or 'N') != 'Y']


def stem(title):
    """판 표시를 뗀 제목 — '…관리지침(개정 2)' 와 '…관리지침(개정3)' 을 같은 자료로 본다."""
    t = re.sub(r'\([^)]*(개정|수정|최종|배포)[^)]*\)|개정\s*\d*판?|20\d\d년?도?|_\d{6}|[\s\-_/·.,()]', '', title)
    return t.lower()


def file_of(r):
    return r.get('atchFileIdPdf') or r.get('atchFileIdHwp') or r.get('atchFileIdEtc') or ''


def compare(src, rows, state):
    """→ (알릴 줄 목록, 새 state). 순수 함수 — 시험은 이 함수로 한다."""
    by_id = {f"{r['pblcClNo']}-{r['pblcClSn']}": r for r in rows}
    alerted, seen = set(state.get('alerted', [])), set(state.get('seen', []))
    first = not state.get('seen')                      # 첫 실행 — 지금 있는 글은 기준선으로만 적는다
    pubs = [it for it in src['items'] if it.get('kind', 'pub') == 'pub']
    mine = {it['pub_id'] for it in pubs}
    out = []

    def once(key, line):
        if key not in alerted:
            alerted.add(key)
            out.append(line)

    for it in pubs:
        r = by_id.get(it['pub_id'])
        if r is None:
            once(f"gone:{it['pub_id']}", f"❓ 「{it['title']}」 — KINS 목록에서 사라졌습니다. 폐기된 자료인지 확인이 필요합니다.")
            continue
        if file_of(r) != it['file'] or str(r.get('lastUpdtDttm') or '') != it['updated']:
            once(f"changed:{it['pub_id']}:{file_of(r)}:{r.get('lastUpdtDttm')}",
                 f"🔄 「{it['title']}」 — KINS 쪽 파일이 바뀌었습니다(수정 {str(r.get('lastUpdtDttm') or '')[:10]}). 챗봇 자료를 다시 넣어야 합니다.")
    stems = {stem(it['title']): it for it in pubs}
    for pid, r in by_id.items():
        if pid in mine:
            continue
        title, cat = (r.get('pblcTitl') or '').strip(), (r.get('pblcClNm') or '').strip()
        if stem(title) in stems:
            once(f'edition:{pid}', f"🆕 「{title}」 — 챗봇에 넣은 「{stems[stem(title)]['title']}」의 새 판으로 보입니다(배포 {r.get('wdtbDt', '')}).")
        elif pid not in seen and not first and cat in src.get('watch_categories', []):
            once(f'new:{pid}', f"📄 「{title}」 — {cat} 분류에 새 자료가 올라왔습니다(배포 {r.get('wdtbDt', '')}). 챗봇에 넣을지 판단해 주십시오.")
    return out, {'alerted': sorted(alerted), 'seen': sorted(seen | set(by_id))}


def send(text):
    tok, chat = os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not tok or not chat:
        print('::warning::TELEGRAM_BOT_TOKEN·TELEGRAM_CHAT_ID 가 없어 보내지 못했습니다')
        return False
    body = urllib.parse.urlencode({'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': 'true'}).encode()
    try:
        return bool(json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', body, timeout=30)).get('ok'))
    except Exception as e:                      # 토큰이 주소에 들어 있어 예외 원문을 찍지 않는다
        print(f'::error::텔레그램 전송 실패 ({type(e).__name__})')
        return False


def main():
    dry, test = '--dry-run' in sys.argv, '--test' in sys.argv
    src = json.load(open(SOURCES, encoding='utf-8'))
    state = json.load(open(STATE, encoding='utf-8')) if os.path.exists(STATE) else {}
    try:
        rows = fetch_list()
    except Exception as e:
        # 못 읽은 날은 알리지도 적지도 않는다. 연속 실패는 워크플로 실패 표시로 드러난다.
        print(f'::error::KINS 간행물 목록을 읽지 못했습니다 ({type(e).__name__}: {str(e)[:120]})')
        return 1
    lines, new_state = compare(src, rows, state)
    try:
        nlines, alerted = compare_notices(src, fetch_notice_files, new_state)
        lines += nlines
        new_state['alerted'] = alerted
    except Exception as e:                      # 공지 쪽만 못 읽은 날 — 간행물 결과는 살린다
        print(f'::warning::KINS 공지 첨부 목록을 읽지 못했습니다 ({type(e).__name__})')
    print(f'KINS 간행물 {len(rows)}건 · 챗봇에 넣은 자료 {len(src["items"])}건 · 알릴 것 {len(lines)}건')
    if test and not lines:
        lines = [f'🔧 간행물 대조 시험 — 이 글이 보이면 배선 정상입니다. (KINS {len(rows)}건, 넣은 자료 {len(src["items"])}건, 변동 없음)']
    if lines:
        text = '📚 KINS 간행물 변동 — 법령 챗봇 자료\n\n' + '\n\n'.join(lines) + '\n\nRASIS → 포털 → 알림마당 → 이용자지원간행물'
        print(text)
        if not dry and not send(text) and not test:
            return 1                            # 못 보냈으면 '알렸다'고 적지 않는다 — 내일 다시 시도
    if not dry:
        with open(STATE, 'w', encoding='utf-8') as f:
            json.dump(new_state, f, ensure_ascii=False, indent=1)
            f.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
