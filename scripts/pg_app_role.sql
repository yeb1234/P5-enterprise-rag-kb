-- 应用账号最小权限：给 kb_app 需要的，不给它不该有的
--
-- 用法（密码从命令行传，不写死在本文件）：
--   psql -U kb -d kb -v app_password="'<强密码>'" -f scripts/pg_app_role.sql
--
-- 设计取舍：
--   * NOSUPERUSER / NOCREATEDB / NOCREATEROLE —— 应用永远不需要建库建角色
--   * 保留 public schema 的 CREATE —— init_db() 启动时会 CREATE TABLE IF NOT EXISTS，
--     去掉 CREATE 会让每次启动都报错。要彻底收掉，得先把建表权挪给迁移脚本。
--   * 只授 DML + 序列 USAGE，不授 TRUNCATE / REFERENCES / TRIGGER
--   * kb_cache_* 是评测残留的临时 schema，一并授权但不清扫（清理由数据治理单独做）

-- 建角色：DO 块里 psql 变量不展开，所以用 \gexec 拼 SQL
SELECT 'CREATE ROLE kb_app LOGIN PASSWORD ' || quote_literal(:'app_password')
       || ' NOSUPERUSER NOCREATEDB NOCREATEROLE'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kb_app')
\gexec

-- 幂等：已存在时只更新密码与属性
ALTER ROLE kb_app WITH LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT CONNECT ON DATABASE kb TO kb_app;

-- schema 层：public 给 USAGE + CREATE，其余只给 USAGE
GRANT USAGE, CREATE ON SCHEMA public TO kb_app;
GRANT USAGE ON SCHEMA agentflow TO kb_app;
GRANT USAGE ON SCHEMA eval_lexical TO kb_app;
GRANT USAGE ON SCHEMA eval_vector TO kb_app;
GRANT USAGE ON SCHEMA kb_depth TO kb_app;
GRANT USAGE ON SCHEMA kb_depth12k TO kb_app;

-- kb_cache_* 是动态建的，逐个授 USAGE
DO $$
DECLARE s text;
BEGIN
    FOR s IN SELECT nspname FROM pg_namespace WHERE nspname LIKE 'kb_cache_%' LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO kb_app', s);
    END LOOP;
END
$$;

-- 现有对象的 DML
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO kb_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA agentflow TO kb_app;
GRANT SELECT ON ALL TABLES IN SCHEMA eval_lexical TO kb_app;
GRANT SELECT ON ALL TABLES IN SCHEMA eval_vector TO kb_app;

DO $$
DECLARE s text;
BEGIN
    FOR s IN SELECT nspname FROM pg_namespace WHERE nspname LIKE 'kb_cache_%' LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO kb_app', s);
    END LOOP;
END
$$;

-- 序列（公开库里当前 0 个，留默认权限防止以后加自增列就断）
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO kb_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA agentflow TO kb_app;

-- 未来由 kb 创建的对象自动继承
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kb_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO kb_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA agentflow GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kb_app;

-- 回执：确认没有超授
SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin
FROM pg_roles WHERE rolname = 'kb_app';

-- ---------------------------------------------------------------------------
-- 表所有权转移（必须做，否则 init_db() 起不来）
--
-- 原因：init_db() 每次启动都会跑 scripts/pg_init.sql，里面有 57 条
-- CREATE INDEX IF NOT EXISTS。索引已存在时它虽然跳过创建，但 PG 仍要求
-- 执行者对该表有 owner 权限，否则报 "must be owner of table documents"，
-- 应用直接崩在 lifespan 里。
--
-- 代价要说清楚：转 owner 之后 kb_app 具备了 ALTER / DROP 这张表的能力，
-- 严格意义上不是「只能读写数据」。但相比 superuser 仍然收掉了
-- 建库、建角色、跨库访问、改 pg_catalog 这些最危险的权力。
--
-- 要彻底做干净，得把 DDL 从 init_db() 拆到独立迁移（由 kb 执行），
-- 应用连 CREATE 权限都不给。那是下一步的事，不在本次范围内。
-- ---------------------------------------------------------------------------
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO kb_app', r.tablename);
    END LOOP;
    FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER SEQUENCE public.%I OWNER TO kb_app', r.sequencename);
    END LOOP;
END
$$;
