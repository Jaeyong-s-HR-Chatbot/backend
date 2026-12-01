-- 인사팀 챗봇 로그 화면(/admin/chat-logs)용 칸. 이미 있는 DB에 한 번 실행 (여러 번 실행해도 됨)
--   dept: 질문한 사람의 부서명 (사번은 저장하지 않음, 민감 질문은 비움)
--   category: 첫 인용 조문의 규정 분야 (rag.documents.category)
--   flagged: 인사팀이 '규정 보완 검토 대상'으로 표시
ALTER TABLE app.chat_log ADD COLUMN IF NOT EXISTS dept TEXT;
ALTER TABLE app.chat_log ADD COLUMN IF NOT EXISTS category TEXT;
ALTER TABLE app.chat_log ADD COLUMN IF NOT EXISTS flagged BOOLEAN NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS chat_log_category_idx ON app.chat_log (category);
