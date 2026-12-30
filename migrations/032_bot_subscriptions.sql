-- Migration 032: подписки бота — дефолты и новые рассылки
-- Новый пользователь (первый /start) получает ТОЛЬКО «Законы, меняющие жизнь»
-- (laws_signed = true). Остальные рассылки опциональны и включаются в /sub.
-- Также колонки для остальных рассылок проекта: weekly, eu, status.

ALTER TABLE bot_subscribers ADD COLUMN IF NOT EXISTS weekly BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_subscribers ADD COLUMN IF NOT EXISTS eu     BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bot_subscribers ADD COLUMN IF NOT EXISTS status BOOLEAN NOT NULL DEFAULT false;

-- Существующие подписчики: включить дефолтную рассылку (раньше default был false)
UPDATE bot_subscribers SET laws_signed = true WHERE laws_signed IS DISTINCT FROM true;

ALTER TABLE bot_subscribers ALTER COLUMN laws_signed SET DEFAULT true;
ALTER TABLE bot_subscribers ALTER COLUMN laws_signed SET NOT NULL;
