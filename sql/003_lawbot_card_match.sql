-- 카드 전용 검색(2026-12-04) — 답으로 다시 쓰지 않고 원문 카드로만 보이는 자료를 지침 답 검색과 가른다.
--   document_type = 'guide' : 수검 가이드·KINS 간행물 → 지침 답(lawbot_guide_match)
--   document_type = 'prep'  : 회원 앱의 수검 준비 항목 + KINS 지적·권고 사례 → 카드
--   document_type = 'sos'   : RASIS 방사선규제해석 SOS(원자력안전위원회 유권해석) → 카드
-- 왜: lawbot_guide_match 는 가까운 10행만 돌려준다. 카드 자료(200행 이상)를 같은 표에 넣자 그 10행을 카드가
--     차지해 지침 후보가 줄었다. 지침 검색은 지침만, 카드 검색은 카드만 보게 한다. 표는 그대로다.
-- 적용: Supabase 콘솔 SQL Editor 에 붙여 1회 실행(여러 번 실행해도 같다).
-- 되돌리기: 002_lawbot_guide.sql 의 lawbot_guide_match 정의를 다시 실행 + drop function lawbot_card_match;

create or replace function lawbot_guide_match(
  query_embedding vector(1024),
  match_count     int default 3
)
returns table (chunk_id text, content text, metadata jsonb, similarity float)
language sql stable
set search_path = public
as $$
  select c.chunk_id, c.content, c.metadata,
         1 - (c.embedding <=> query_embedding) as similarity
    from lawbot_guide_chunks c
   where coalesce(c.metadata->>'document_type', 'guide') = 'guide'
   order by c.embedding <=> query_embedding
   limit greatest(1, least(match_count, 10));
$$;

create or replace function lawbot_card_match(
  query_embedding vector(1024),
  kind            text,
  match_count     int default 6
)
returns table (chunk_id text, content text, metadata jsonb, similarity float)
language sql stable
set search_path = public
as $$
  select c.chunk_id, c.content, c.metadata,
         1 - (c.embedding <=> query_embedding) as similarity
    from lawbot_guide_chunks c
   where c.metadata->>'document_type' = kind
   order by c.embedding <=> query_embedding
   limit greatest(1, least(match_count, 10));
$$;

revoke all on function lawbot_card_match(vector, text, int) from public;
grant execute on function lawbot_card_match(vector, text, int) to authenticated, service_role;
