#!/usr/bin/env python3
"""질문 1건 → 검색 → 답변. **서빙 경로의 기준 구현**(챗 런타임이 TS 로 옮겨 적을 원본).

흐름 (결정 4 — 현행으로 답하고, 바뀔 예정이면 덧붙인다):
  1. 질의 임베딩            _query.expand(용어 병기) → _embed.embed_query  (gemini-embedding-001 · RETRIEVAL_QUERY · 1024)
  2. 현행 검색              RPC lawbot_match(as_of)      — 기준일에 시행 중인 판본만
  3. 시행예정 조회          RPC lawbot_upcoming(chunk_ids) — 회수된 조문의 미래 판본
  4. 생성                   Gemini (결정 1.6) — _prompt.SYS + SYS_UPCOMING
  5. 개정 추적 대장 매칭    data/amendment-tracker.yaml — 공포 전 동향. **생성에 넘기지 않고** 따로 반환
  반환: 답변 · 근거 조문(시행일) · 시행예정 조문(시행일) · 입법 진행 중(확정 아님)

사용:
  python3 scripts/_ask.py "방사선작업종사자의 선량한도는?"
  python3 scripts/_ask.py --as-of 2027-01-01 "..."     # 그 날짜에 물었다면
  python3 scripts/_ask.py --json "..."                 # 런타임이 돌려줄 형태 그대로
전제: .env 의 GEMINI_API_KEY · SUPABASE_URL · SUPABASE_SERVICE_ROLE_KEY.
⚠️ 생성은 실결제(질문 1건 ≈ $0.007). AI Studio 프로젝트 `radsafety` 월 상한을 서빙과 공유.
"""
import argparse, datetime, json, os, re, sys
import requests
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _embed import embed_query            # noqa: E402  (.env 로드 포함)
from _prompt import SYS, SYS_UPCOMING, SYS_GUIDE, SYS_GUIDE_DIFF, SYS_PUB, SYS_PUB_DIFF, SYS_BASIS, SYS_ADDENDA     # noqa: E402
from _query import expand                 # noqa: E402
from _verify import check                 # noqa: E402

GEN_MODEL = os.environ.get('GEN_MODEL', 'gemini-3.6-flash')
GEMINI_EP = 'https://generativelanguage.googleapis.com/v1beta'
TOPK = 8             # 2026-11-27 5→8: 다단계 질문에서 필요한 조문 인용 19→22/30, 나빠진 신호 없음, 입력 +48% (_topk_eval.py)
CAP = 20000          # 근거 청크 본문 상한 — _rag_answer.py 와 같다(별표 표를 행 중간에서 자르지 않게)
UP_MAX, UP_CAP = 8, 6000   # 시행예정 자료는 덧붙임용이라 근거보다 좁게 준다
# 지침(수검 가이드) — 법령과 다른 표·다른 답. 유사도가 이 값을 넘는 조각이 있을 때만 지침 답을 만든다.
# 잠정값(2026-11-27, 질문 4개 실측: 관련 0.72~0.79 · 무관 0.67). 지침 평가 문항으로 다시 정할 것.
GUIDE_K, GUIDE_MIN = 3, 0.70
GUIDE_POOL = 10        # 편(Part)으로 거르기 전 후보 수(lawbot_guide_match 상한)
GUIDE_FETCH = 40      # 수검 준비 항목 조각이 섞여 와도 지침 후보 GUIDE_POOL 개가 남도록
# 가이드는 수검자 종류별 세 편이고 같은 절 제목이 편마다 되풀이된다. 편을 가리지 않으면 허가사용자(병원) 질문에
# 업무대행자 편 조각이 섞여 답에 들어간다(2026-11-27 운영 화면에서 확인). 질문 낱말로 한 편만 고른다 — 기본은 Part 1.
PARTS = [('Part 2', ('업무대행',)), ('Part 3', ('운반', '포장', '운송'))]
DIFF_MAX, DIFF_CAP = 2, 5000    # 차이 한 줄을 위해 넘기는 현행 조문 — 개정된 인용 조문 중 앞의 몇 개만


def _rpc(name, body):
    url, key = os.environ['SUPABASE_URL'].rstrip('/'), os.environ['SUPABASE_SERVICE_ROLE_KEY']
    r = requests.post(f'{url}/rest/v1/rpc/{name}', json=body, timeout=60,
                      headers={'apikey': key, 'Authorization': f'Bearer {key}'})
    if not r.ok:
        raise RuntimeError(f'{name} {r.status_code}: {r.text[:300]}')
    return r.json()


CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'


def disp(row):
    """근거 카드·프롬프트 [자료 n] 제목. 런타임 ask.ts 의 title() 과 같은 규칙.

    · 조문: "법령 제N조제M항(조 제목)" — 항 라벨 ⑤ 는 '제5항' 으로 푼다.
    · 별표: "법령 별표N 표1 행1~10 — 별표 제목(제N조 관련)". 별표 청크의 article 은 *위임 조문*이라
      그걸 제목에 쓰면 별표가 조문으로 보인다(2026-11-21 수정 전 결함).
    """
    m = row.get('metadata') or {}
    law, sub, at = m.get('law_title', '?'), m.get('subunit', ''), m.get('article_title', '')
    if m.get('attachment_no'):
        t = f"{law} {m['attachment_no']}"
        if sub:
            t += f' {sub}'
        else:
            pm = re.search(r'_p(\d+)$', row.get('chunk_id', ''))
            if pm:
                t += f' ({pm.group(1)}번째 부분)'
        return f'{t} — {at}' if at else t
    sub = re.sub(f'^([{CIRCLED}])\\s*', lambda x: f'제{CIRCLED.index(x.group(1)) + 1}항', sub)
    return f"{law} {m.get('article', '')}{sub}" + (f'({at})' if at else '')


def kdate(d):
    y, m, dd = d.split('-')
    return f'{y}년 {int(m)}월 {int(dd)}일'


def _kst_today():
    import datetime
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()


def qvec(question):
    return '[' + ','.join(f'{x:.7f}' for x in embed_query(expand(question))) + ']'   # 검색에만 용어 병기


def guide_title(g):
    m = g.get('metadata') or {}
    if is_pub(g):                    # KINS 이용자지원간행물 — 편이 없다
        return f"{m.get('short') or m.get('law_title')} {m.get('section', '')} (p.{m.get('printed_pages', '?')})"
    crumbs = [x for x in (m.get('part'), m.get('section') or m.get('chapter'), m.get('subsection')) if x]
    return f"수검 가이드(2022) {' > '.join(crumbs)} (p.{m.get('printed_pages', '?')})"


def is_pub(g):
    return ((g.get('metadata') or {}).get('guide_id') or 'kins2022') != 'kins2022'


def guide_part(question):
    """질문이 가리키는 편. 런타임 ask.ts 의 guidePart() 와 같은 규칙."""
    return next((p for p, words in PARTS if any(w in question for w in words)), 'Part 1')


def current_article(cite, today, rule=False):
    """'원자력안전법 시행규칙 제121조' → 기준일 현행 본문(조각이 여럿이면 이어 붙임)."""
    law, art = cite.rsplit(' ', 1)
    url, key = os.environ['SUPABASE_URL'].rstrip('/'), os.environ['SUPABASE_SERVICE_ROLE_KEY']
    r = requests.get(f'{url}/rest/v1/lawbot_chunks', timeout=60, headers={'apikey': key, 'Authorization': f'Bearer {key}'},
                     params={'select': 'chunk_id,content', 'metadata->>law_title': f'eq.{law}', 'metadata->>article': f'eq.{art}',
                             # 고시는 수치가 별표에 있다 — 그 조가 위임한 별표 조각까지 함께 가져온다
                             'metadata->>document_type': 'in.(admin_rule,attachment)' if rule else 'eq.law', 'effective_from': f'lte.{today}',
                             'or': f'(effective_to.is.null,effective_to.gt.{today})', 'order': 'chunk_id'})
    r.raise_for_status()
    return '\n'.join(x['content'] for x in r.json())[:DIFF_CAP]


def cited_only(sources, answer):
    """「지침 근거」 줄이 가리킨 쪽(p.N)의 조각만 남긴다. 하나도 못 맞추면 전부 둔다. 런타임 ask.ts 와 같은 규칙."""
    line = next((l for l in answer.splitlines() if l.strip().startswith('「지침 근거」')), '')
    keep = [s for s in sources if (re.search(r'\(p\.[^)]*\)$', s['title']) or [''])[0] in line and line]
    return keep or sources


def guide_hits(question, vec):
    """지침 검색(생성 전). 한 번에 한 자료로만 답한다 — 가장 가까운 조각이 속한 자료(수검 가이드 또는 간행물 1종)."""
    part = guide_part(question)
    # 같은 표에 수검 준비 항목(document_type='prep', 카드로만 보이는 자료)이 함께 있다 — 넉넉히 받아 지침 조각만 남긴다
    found = [g for g in _rpc('lawbot_guide_match', {'query_embedding': vec, 'match_count': GUIDE_FETCH})
             if (g.get('metadata') or {}).get('document_type') not in ('prep', 'sos')][:GUIDE_POOL]
    pool = [g for g in found
            if g['similarity'] >= GUIDE_MIN and (is_pub(g) or (g.get('metadata') or {}).get('part', '').startswith(part))]
    if not pool:
        return []
    gid = (pool[0].get('metadata') or {}).get('guide_id') or 'kins2022'
    return [g for g in pool if ((g.get('metadata') or {}).get('guide_id') or 'kins2022') == gid][:GUIDE_K]


BASIS_MAX = 6


def basis_rows(ghits, today):
    """간행물이 기대는 조문(meta.json basis)의 기준일 현행 조각 — 법령 답의 근거 자료에 보탠다. 런타임 ask.ts 와 같은 규칙.
    간행물의 낱말(폐칼럼 등)은 조문에 없어 질문만으로는 검색되지 않는다. 유사도는 맞은 간행물 조각의 값을 물려준다."""
    if not ghits or not is_pub(ghits[0]):
        return []
    url, key = os.environ['SUPABASE_URL'].rstrip('/'), os.environ['SUPABASE_SERVICE_ROLE_KEY']
    out = []
    for b in (ghits[0].get('metadata') or {}).get('basis', []):
        law, art = b['cite'].rsplit(' ', 1)
        r = requests.get(f'{url}/rest/v1/lawbot_chunks', timeout=60, headers={'apikey': key, 'Authorization': f'Bearer {key}'},
                         params={'select': 'chunk_id,content,metadata,effective_from,effective_to', 'metadata->>law_title': f'eq.{law}',
                                 'metadata->>article': f'eq.{art}', 'metadata->>document_type': 'in.(law,admin_rule)',
                                 'effective_from': f'lte.{today}', 'or': f'(effective_to.is.null,effective_to.gt.{today})', 'order': 'chunk_id'})
        r.raise_for_status()
        out += [{**x, 'similarity': ghits[0]['similarity'], 'basis_of': (ghits[0].get('metadata') or {}).get('law_title', '')} for x in r.json()]
    return out[:BASIS_MAX]


def ask_guide(question, vec, today=None, hits=None):
    """지침 답. 관련 조각이 없으면 None(둘째 칸을 띄우지 않는다). 법령 답과 독립이다."""
    hits = guide_hits(question, vec) if hits is None else hits
    if not hits:
        return None
    gid = (hits[0].get('metadata') or {}).get('guide_id') or 'kins2022'
    pub = is_pub(hits[0])
    m0 = hits[0].get('metadata') or {}
    body = '\n\n---\n\n'.join(f"[지침 {n}] {guide_title(g)}\n{g['content'][:CAP]}" for n, g in enumerate(hits, 1))
    changed, seen = [], set()
    for g in hits:                     # 지침이 인용한 조문 중 발간 뒤 개정·변경예정인 것(빌드 때 계산해 둔 값)
        for c in (g.get('metadata') or {}).get('cites_changed', []):
            if c['cite'] not in seen:
                seen.add(c['cite'])
                changed.append(c)
    prompt = SYS_GUIDE
    if pub:
        prompt = (SYS_PUB.replace('{publisher}', m0.get('publisher', '')).replace('{title}', m0.get('law_title', ''))
                  .replace('{published}', m0.get('published_label', '')))
    amended = [c for c in changed if c.get('amended')][:DIFF_MAX]
    cur = [(c['cite'], current_article(c['cite'], today or _kst_today(), rule=bool(c.get('whole')))) for c in amended]
    cur = [(c, t) for c, t in cur if t]
    if cur:
        prompt += f"\n{SYS_PUB_DIFF if pub else SYS_GUIDE_DIFF}"
    if pub:
        prompt += f'\n\n기준일: {today or _kst_today()}'      # 기한이 있는 경과 조치를 오늘과 견주게 한다
    prompt += f'\n\n[지침 자료]\n{body}'
    if cur:
        prompt += '\n\n[현행 조문]\n' + '\n\n---\n\n'.join(f'[현행] {c}\n{t}' for c, t in cur)
    answer, usage = generate(f'{prompt}\n\n[질문]\n{question}')
    if '「지침 근거」 없음' in answer or '해당 내용이 없습니다' in answer[:40]:
        return None                    # 모델이 관련 없다고 본 경우 — 빈 칸을 띄우지 않는다
    return {'answer': answer, 'changed': changed, 'guide_id': gid,
            'sources': cited_only([{'chunk_id': g['chunk_id'], 'title': guide_title(g), 'similarity': round(g['similarity'], 3)} for g in hits], answer),
            'usage': {'in': usage.get('promptTokenCount'), 'out': usage.get('candidatesTokenCount')}}


def retrieve(question, as_of=None, k=None, vec=None):
    k = k or TOPK                      # 호출 시점 값 — 평가 스크립트가 TOPK 를 바꿔 가며 잰다
    vec = vec or qvec(question)
    hits = _rpc('lawbot_match', {'query_embedding': vec, 'match_count': k, 'as_of': as_of})
    up = _rpc('lawbot_upcoming', {'chunk_ids': [h['chunk_id'] for h in hits], 'as_of': as_of}) if hits else []
    return hits, up[:UP_MAX]


AMEND_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'amend-history.json')
ADD_MAX, ADD_CAP = 2, 1500


def recent_addenda(hits, today):
    """근거 조문 가운데 최근 1년 안에 개정된 것의 그 개정 부칙. 런타임 ask.ts(amended.ts) 와 같은 규칙."""
    try:
        d = json.load(open(AMEND_PATH, encoding='utf-8'))
    except OSError:
        return []
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days=365)).isoformat()
    latest, by_key = {}, {a['key']: a for a in d.get('addenda', [])}
    for x in d['items']:                      # 새 것부터 정렬돼 있다
        k = (x['law_title'], x['article'])
        if since <= x['effective'] <= today and k not in latest:
            latest[k] = x
    out, seen = [], set()
    for h in hits:
        m = h.get('metadata') or {}
        if m.get('attachment_no'):
            continue
        x = latest.get((m.get('law_title'), m.get('article')))
        a = by_key.get(x['addenda_key']) if x and x.get('addenda_key') else None
        if a and a['key'] not in seen:
            seen.add(a['key'])
            out.append(a)
    return out[:ADD_MAX]


def build_prompt(question, hits, up, as_of, addenda=()):
    parts = []
    for n, h in enumerate(hits, 1):
        note = f" (시행 {h['effective_from']}" + (f", {h['effective_to']} 삭제 또는 개정 예정" if h.get('effective_to') else '') + ')'
        tag = ' 〔안내자료 근거〕' if h.get('basis_of') else ''
        parts.append(f"[자료 {n}] {disp(h)}{tag}{note}\n{h['content'][:CAP]}")
    basis_of = next((h['basis_of'] for h in hits if h.get('basis_of')), None)
    sys_ = f"{SYS}\n{SYS_UPCOMING}" + (f"\n{SYS_BASIS.replace('{title}', basis_of)}" if basis_of else '') + (f'\n{SYS_ADDENDA}' if addenda else '')
    p = f"{sys_}\n\n기준일: {as_of or '오늘'}\n\n[근거 자료]\n" + '\n\n---\n\n'.join(parts)
    if up:
        p += '\n\n[시행예정 자료]\n' + '\n\n---\n\n'.join(
            f"[예정 {n}] {disp(u)} — {kdate(u['effective_from'])}부터 시행\n{u['content'][:UP_CAP]}"
            for n, u in enumerate(up, 1))
    if addenda:
        p += '\n\n[개정 부칙]\n' + '\n\n---\n\n'.join(
            f"[부칙 {n}] {a['law_title']} — {a['effective']} 시행 개정\n{a['text'][:ADD_CAP]}" for n, a in enumerate(addenda, 1))
    return p + f'\n\n[질문]\n{question}'


def generate(prompt):
    r = requests.post(f'{GEMINI_EP}/models/{GEN_MODEL}:generateContent',
                      headers={'x-goog-api-key': os.environ['GEMINI_API_KEY']},
                      json={'contents': [{'parts': [{'text': prompt}]}],
                            'generationConfig': {'temperature': 0}}, timeout=300)
    if not r.ok:
        raise RuntimeError(f'gemini {r.status_code}: {r.text[:300]}')
    d = r.json()
    cand = (d.get('candidates') or [{}])[0]
    txt = ''.join(p.get('text', '') for p in cand.get('content', {}).get('parts') or []).strip()
    if not txt:
        raise RuntimeError(f'gemini 빈 응답 (finishReason={cand.get("finishReason")})')
    return txt, d.get('usageMetadata', {})


TRACKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'amendment-tracker.yaml')


def pending(question, hits):
    """개정 추적 대장에서 이 질문·근거에 걸리는 열린 항목. 런타임(tracker.ts)과 같은 규칙."""
    items = (yaml.safe_load(open(TRACKER, encoding='utf-8')) or {}).get('items', [])
    got = []
    for it in items:
        if it.get('closed'):
            continue
        by_kw = any(k in question for k in it.get('keywords', []))
        by_src = any((h.get('metadata') or {}).get('law_title') == it['law'] and
                     ((h['metadata'].get('attachment_no') in it.get('targets', [])) or
                      (h['metadata'].get('article') in it.get('targets', [])))
                     for h in hits)
        if by_kw or by_src:
            got.append(it)
    return got


def ask(question, as_of=None, guide=True):
    vec = qvec(question)
    hits, up = retrieve(question, as_of, vec=vec)
    ghits = guide_hits(question, vec) if guide else []
    basis = basis_rows(ghits, as_of or _kst_today())      # 간행물이 맞았으면 그것이 기대는 조문을 근거 자료 앞에 둔다
    if basis:
        hits = basis + [h for h in hits if h['chunk_id'] not in {b['chunk_id'] for b in basis}]
    addenda = recent_addenda(hits, as_of or _kst_today())
    answer, usage = generate(build_prompt(question, hits, up, as_of, addenda))
    return {
        'guide': ask_guide(question, vec, as_of, hits=ghits) if guide else None,
        'addenda': [a['key'] for a in addenda],      # 지침 답(없으면 None) — 법령 답과 섞지 않는다
        'question': question, 'as_of': as_of, 'answer': answer,
        'sources': [{'chunk_id': h['chunk_id'], 'title': disp(h), 'effective_from': h['effective_from'],
                     'effective_to': h.get('effective_to'), 'similarity': round(h['similarity'], 3)} for h in hits],
        'upcoming': [{'chunk_id': u['chunk_id'], 'title': disp(u), 'effective_from': u['effective_from']} for u in up],
        'pending': pending(question, hits),
        # 검증 표시(전문가 보조용 — 막지 않고 경고만). 런타임 verify.ts 와 같은 규칙.
        'checks': check(answer, [{'similarity': h['similarity'], 'title': disp(h), 'content': h['content']} for h in hits]
                        + [{'similarity': 0, 'title': f"{a['law_title']} 부칙 " + ' '.join(re.findall(r'제\d+조', a['text'])), 'content': a['text']} for a in addenda],
                        [u['content'] for u in up]),
        'usage': {'in': usage.get('promptTokenCount'), 'out': usage.get('candidatesTokenCount')},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('question')
    ap.add_argument('--as-of', help='YYYY-MM-DD (기본: 한국 날짜 오늘)')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    out = ask(a.question, a.as_of)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    print(out['answer'])
    print('\n── 검색된 현행 조문')
    for s in out['sources']:
        tail = f" → {s['effective_to']} 변경" if s['effective_to'] else ''
        print(f"  {s['similarity']:.3f} {s['title']} (시행 {s['effective_from']}{tail})")
    if out['upcoming']:
        print('── 시행예정 판본')
        for u in out['upcoming']:
            print(f"  {u['effective_from']} {u['title']}")
    for it in out['pending']:
        print(f"── 입법 진행 중(확정 아님): {it['title']} — {it['current']} → {it['proposed']} "
              f"· {it['status']} · 시행 목표 {it.get('expected_effective', '미정')} · {it['confidence']}")
    g = out['guide']
    if g:
        print('\n══ 수검 가이드(KINS 2022년판)\n' + g['answer'])
        for s_ in g['sources']:
            print(f"  {s_['similarity']:.3f} {s_['title']}")
        for c_ in g['changed']:
            print(f"  ⚠ 지침 발간 뒤 변경: {c_['cite']}" + (' 현행 법령에 없음(삭제·이동)' if c_.get('gone') else '') + (f" 개정 {c_['amended']}" if c_['amended'] else '') + (f" · {c_['upcoming']} 변경 예정" if c_['upcoming'] else ''))
    c = out['checks']
    print(f"── 검증: 근거 강도 {c['strength']}({c['top']}) · 원문에 없는 수치 {c['unsupportedNumbers'] or '없음'}"
          f" · 검색 근거에 없는 인용 {c['uncitedRefs'] or '없음'}")
    print(f"── 토큰 입력 {out['usage']['in']} · 출력 {out['usage']['out']}")


if __name__ == '__main__':
    main()
