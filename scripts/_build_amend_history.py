#!/usr/bin/env python3
"""최근 개정 이력 — 조문마다 "언제 바뀌었고, 바뀌기 전에는 어땠는가" (2026-12-03).

산출 = data/amend-history.json. 법령 챗봇(radsafety-lawbot)이 이 파일을 읽어
  ① 답의 근거 조문이 최근 1년 안에 바뀌었으면 한 줄로 알리고 ② /amended 화면에서 개정 전후를 나란히 보여 준다.
radsafety 앱은 같은 파일로 회원에게 "법령 개정 시행" 알림을 보낸다.

원천 = 이 저장소의 git 이력. data/laws·data/admin-rules 의 파일은 공포본(법령MST·행정규칙일련번호)이 바뀔 때마다
덮어써지므로, 이력을 거슬러 올라가면 직전 공포본이 남아 있다. 이웃한 두 공포본을 조문 단위로 견준다
(_amend_selfdiff.diff_articles — 미러 재가공에 의한 글자 흔들림은 같은 공포본 안이라 걸러진다).

한계(화면에도 적는다):
  · 이력은 저장소가 생긴 2026-06 부터다. 그 전의 개정은 "바뀌기 전" 본문이 없다.
  · 공포본 기준이다. 한 공포본에 시행일이 여럿인 법률은 조문별 실제 시행일과 다를 수 있다 — 날짜는 그 공포본의 시행일자.
  · 별표·서식의 변경은 담지 않는다(조문 본문 + 그 개정으로 새로 붙은 부칙).
git 이력 전체가 필요하다 — CI 는 fetch-depth: 0.
"""
import datetime, glob, json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _amend_selfdiff import diff_articles   # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
OUT = f'{ROOT}/data/amend-history.json'
WINDOW_DAYS = 365
KINDS = [('data/laws', 'law', '법령MST', '제목'), ('data/admin-rules', 'admin_rule', '행정규칙일련번호', '행정규칙명')]


def git(*a):
    return subprocess.run(['git', '-C', ROOT, *a], capture_output=True, text=True, check=True).stdout


def fm(text):
    m = re.match(r'^---\n(.*?)\n---\n', text, re.S)
    out = {}
    for line in (m.group(1) if m else '').split('\n'):
        k = re.match(r"^([^\s:#][^:]*):\s*'?([^']*)'?\s*$", line)
        if k:
            out[k.group(1)] = k.group(2)
    return out


def clean(body):
    """조문 본문에서 머리 기호·이스케이프를 걷어 사람이 읽는 글로."""
    t = re.sub(r'^#{3,5}\s*', '', body.strip(), flags=re.M)
    t = re.sub(r'\\([.()\-\[\]])', r'\1', t)
    return re.sub(r'\n{3,}', '\n\n', t).strip()


ADD_HEAD = re.compile(r'^(?:#{1,6}\s*)?부\s*칙[^\n<]*<[^>\n]*>', re.M)


def addenda_blocks(text):
    """부칙 묶음 → {머리줄: 본문}. 머리줄 예: '부칙 <제2132호,2026.7.9>'. 개정마다 하나씩 쌓인다."""
    ms = list(ADD_HEAD.finditer(text))
    out = {}
    for i, m in enumerate(ms):
        head = re.sub(r'^#{1,6}\s*', '', m.group(0)).strip()
        body = text[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(text)]
        out[re.sub(r'\s+', '', head)] = (head, re.sub(r'\n{2,}', '\n', clean(body)).strip())
    return out


def versions(path):
    """파일의 공포본 목록(오래된 것부터). [(key, frontmatter, text)] — 같은 공포본은 가장 나중 커밋의 글."""
    out = []
    for rev in git('log', '--format=%H', '--reverse', '--', path).split():
        try:
            text = git('show', f'{rev}:{path}')
        except subprocess.CalledProcessError:
            continue                             # 그 커밋에서 지워졌던 경우
        yield_ = (fm(text), text)
        out.append(yield_)
    return out


def main():
    kst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date()
    today = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--today=')), kst.isoformat())
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days=WINDOW_DAYS)).isoformat()
    items, addenda = [], []
    for folder, doctype, keyname, titlename in KINDS:
        for path in sorted(glob.glob(f'{ROOT}/{folder}/*.md')):
            rel = os.path.relpath(path, ROOT)
            vs, prev = [], None
            for f, text in versions(rel):
                k = f.get(keyname)
                if not k:
                    continue
                if vs and vs[-1][0] == k:
                    vs[-1] = (k, f, text)        # 같은 공포본 — 재가공된 최신 글로 바꿔 둔다
                elif any(v[0] == k for v in vs):
                    continue                     # 미러가 잠깐 옛 공포본으로 되돌아간 것 — 개정이 아니다(같은 개정이 두 번 잡힌다, 2026-12-05)
                else:
                    vs.append((k, f, text))
            # 작업 폴더의 글(아직 커밋 전 — CI 는 수집 직후 커밋 전에 이 스크립트를 돈다)을 가장 새 판으로 본다
            cur = open(path, encoding='utf-8').read()
            kc = fm(cur).get(keyname)
            if kc and vs and vs[-1][0] == kc:
                vs[-1] = (kc, fm(cur), cur)
            elif kc and not any(v[0] == kc for v in vs):
                vs.append((kc, fm(cur), cur))
            for (k0, f0, t0), (k1, f1, t1) in zip(vs, vs[1:]):
                eff = f1.get('시행일자', '')
                if not eff or eff > today or eff < since:
                    continue                     # 아직 시행 전(개정 예정 화면의 몫)이거나 1년이 지난 것
                res = diff_articles(t0, t1)
                # 이 개정으로 새로 붙은 부칙(시행일·경과조치). 조문 본문에는 없는 "언제까지 종전대로 해도 되는가"가 여기 있다.
                old_add, new_add = addenda_blocks(res['_addenda']['old']), addenda_blocks(res['_addenda']['new'])
                fresh = [v for k, v in new_add.items() if k not in old_add]
                title = f1.get(titlename) or os.path.basename(path)[:-3].replace('_', ' ')
                if fresh and (res['changed'] or res['added'] or res['removed']):
                    addenda.append({'key': f'{title}:{eff}', 'document_type': doctype, 'law_title': title, 'effective': eff,
                                    'header': ' / '.join(h for h, _ in fresh),
                                    'text': '\n\n'.join(f'{h}\n{b}' for h, b in fresh)[:6000]})
                for kind, arts in (('changed', res['changed']), ('added', res['added']), ('removed', res['removed'])):
                    for no in arts:
                        old, new = res['_old'].get(no), res['_new'].get(no)
                        items.append({
                            'id': f"{doctype}:{title}:{no}:{eff}",
                            'document_type': doctype, 'law_title': title, 'article': no,
                            'article_title': (new or old or {}).get('title', ''),
                            'kind': kind,                      # changed 개정 · added 신설 · removed 삭제
                            'effective': eff,
                            'promulgated': f1.get('공포일자') or f1.get('발령일자') or '',
                            'amend_type': f1.get('제개정구분', ''),   # 고시만(일부개정·타법개정 등)
                            'addenda_key': f'{title}:{eff}' if fresh else '',
                            'before': clean(old['body']) if old else '',
                            'after': clean(new['body']) if new else '',
                        })
    # 한 조가 1년 안에 여러 번 바뀌었으면 전부 남긴다(최신이 앞). 답의 한 줄에는 가장 최근 것만 쓴다.
    # id 는 앱의 알림 저장 열쇠다 — 겹치면 저장이 통째로 실패한다. 마지막 방어선으로 한 번 더 거른다.
    items = list({x['id']: x for x in items}.values())
    addenda = list({x['key']: x for x in addenda}.values())
    items.sort(key=lambda x: (x['effective'], x['law_title'], x['article']), reverse=True)
    out = {'generated': today, 'since': since, 'window_days': WINDOW_DAYS,
           'note': '공포본 기준 · 조문 본문과 그 개정의 부칙(별표·서식 제외) · 이력은 2026-06 이후',
           'items': items, 'addenda': addenda}
    old = json.load(open(OUT, encoding='utf-8')) if os.path.exists(OUT) else None
    if old and {k: v for k, v in old.items() if k not in ('generated', 'since')} == {k: v for k, v in out.items() if k not in ('generated', 'since')} \
            and '--force' not in sys.argv:
        print(f'개정 이력 {len(items)}건 · 변동 없음(파일 그대로)')
        return 0
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write('\n')
    from collections import Counter
    c = Counter((x['law_title'], x['effective']) for x in items)
    print(f'개정 이력 {len(items)}건 (최근 {WINDOW_DAYS}일, {since}~{today})')
    for (t, e), n in sorted(c.items(), key=lambda x: x[0][1], reverse=True):
        print(f'  {e} {t} — {n}개 조')
    return 0


if __name__ == '__main__':
    sys.exit(main())
