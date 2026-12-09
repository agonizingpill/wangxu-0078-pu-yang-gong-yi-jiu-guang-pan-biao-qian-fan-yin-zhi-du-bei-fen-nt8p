-- 基金按月核片目额度：归档签单结清模型（040）
-- 口径固定：修复版一律按【基金摘要】归属到 film_catalog_titles；
-- 捐赠方作品只作来源证据快照，不另占片目额度。

-- 基金片目单（片目归属的权威条目，fund_summary_sha 为基金认定的内容摘要）
CREATE TABLE film_catalog_titles (
    code text PRIMARY KEY CHECK (code ~ '^[A-Z0-9-]{3,35}$'),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    fund_summary_sha text NOT NULL CHECK (fund_summary_sha ~ '^[0-9a-f]{64}$'),
    notes text,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 捐赠方作品（同片多份/修复版的捐赠方侧记录，可链接到对应基金片目）
CREATE TABLE donor_works (
    code text PRIMARY KEY CHECK (code ~ '^[A-Z0-9-]{3,35}$'),
    donor text NOT NULL CHECK (length(donor) BETWEEN 1 AND 80),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    work_summary_sha text CHECK (work_summary_sha IS NULL OR work_summary_sha ~ '^[0-9a-f]{64}$'),
    catalog_code text REFERENCES film_catalog_titles(code),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 月度额度期：period_month 是业务归属月份（YYYY-MM），与记录到达时间解耦；
-- 晚到的核对记录仍写入原 period_month。
CREATE TABLE quota_months (
    period_month char(7) PRIMARY KEY CHECK (period_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    quota_units integer NOT NULL CHECK (quota_units > 0),
    policy text NOT NULL DEFAULT 'fund_summary' CHECK (policy IN ('fund_summary','donor_work')),
    enforce_quota boolean NOT NULL DEFAULT true,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz
);

-- 当月片目单：基金当月核到的片目及分配额度（报告中标注 on_plan）
CREATE TABLE quota_month_titles (
    period_month char(7) NOT NULL REFERENCES quota_months(period_month) ON DELETE CASCADE,
    catalog_code text NOT NULL REFERENCES film_catalog_titles(code),
    allocated_units integer NOT NULL DEFAULT 1 CHECK (allocated_units >= 0),
    PRIMARY KEY (period_month, catalog_code)
);

-- 归档签单主单（从归档签单入口录入；幂等键保证重试/补交不重复入账）
CREATE TABLE checkout_orders (
    code text PRIMARY KEY CHECK (code ~ '^[A-Z0-9-]{3,35}$'),
    period_month char(7) NOT NULL REFERENCES quota_months(period_month),
    idempotency_key text NOT NULL UNIQUE,
    request_sha text NOT NULL CHECK (length(request_sha) = 64),
    source_record_id text UNIQUE,
    source text NOT NULL DEFAULT 'entry' CHECK (source IN ('entry','reconciliation','supplement','retry')),
    status text NOT NULL DEFAULT 'registered' CHECK (status IN ('registered','reconciled')),
    note text,
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    received_at timestamptz NOT NULL DEFAULT now(),
    reconciled_by text REFERENCES users(username),
    reconciled_at timestamptz,
    report jsonb
);
CREATE INDEX checkout_orders_month_idx ON checkout_orders(period_month);
CREATE INDEX checkout_orders_status_idx ON checkout_orders(status);
CREATE INDEX checkout_orders_received_idx ON checkout_orders(received_at);

-- 签单清单行：每份签出实物一行，绑定它自己的归档清单
-- （归档清单 1:1 绑定盘环 physical_ring、标签光学证据、只读回执 device_receipt 与读回摘要）
CREATE TABLE checkout_order_lines (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_code text NOT NULL REFERENCES checkout_orders(code) ON DELETE CASCADE,
    line_no integer NOT NULL CHECK (line_no > 0),
    manifest_code text NOT NULL REFERENCES archive_manifests(code),
    accession_code text NOT NULL REFERENCES disc_accessions(code),
    period_month char(7) NOT NULL REFERENCES quota_months(period_month),
    catalog_code text NOT NULL REFERENCES film_catalog_titles(code),
    donor_work_code text REFERENCES donor_works(code),
    restored boolean NOT NULL DEFAULT false,
    attribution_basis text NOT NULL CHECK (attribution_basis IN ('fund_summary','donor_work')),
    observed_sha text NOT NULL CHECK (observed_sha ~ '^[0-9a-f]{64}$'),
    physical_ring text NOT NULL,
    evidence jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (order_code, line_no)
);
CREATE INDEX checkout_lines_order_idx ON checkout_order_lines(order_code);
CREATE INDEX checkout_lines_manifest_idx ON checkout_order_lines(manifest_code);
CREATE INDEX checkout_lines_month_catalog_idx ON checkout_order_lines(period_month, catalog_code);

-- 额度占用台账（去重后的片目额度单位）：
-- 占用键 = 月份 + 基金片目 + 读回摘要；摘要相同的多份实物合并为一行、只占一个额度。
CREATE TABLE quota_charges (
    period_month char(7) NOT NULL REFERENCES quota_months(period_month),
    catalog_code text NOT NULL REFERENCES film_catalog_titles(code),
    observed_sha text NOT NULL CHECK (observed_sha ~ '^[0-9a-f]{64}$'),
    charge_key text NOT NULL UNIQUE,
    copy_count integer NOT NULL DEFAULT 1 CHECK (copy_count > 0),
    first_order_code text NOT NULL REFERENCES checkout_orders(code),
    first_line_id bigint NOT NULL,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (period_month, catalog_code, observed_sha)
);
CREATE INDEX quota_charges_month_idx ON quota_charges(period_month);
CREATE INDEX quota_charges_catalog_idx ON quota_charges(period_month, catalog_code);

-- 逐行入账凭据（只追加、不更新不删除）：每份实物的当时依据永久留痕。
CREATE TABLE quota_charge_occurrences (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    period_month char(7) NOT NULL REFERENCES quota_months(period_month),
    order_code text NOT NULL REFERENCES checkout_orders(code),
    line_id bigint NOT NULL UNIQUE REFERENCES checkout_order_lines(id),
    manifest_code text NOT NULL,
    accession_code text NOT NULL,
    physical_ring text NOT NULL,
    observed_sha text NOT NULL,
    catalog_code text NOT NULL,
    donor_work_code text,
    restored boolean NOT NULL,
    attribution_basis text NOT NULL,
    charge_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX qco_month_charge_idx ON quota_charge_occurrences(period_month, charge_key);
CREATE INDEX qco_month_catalog_idx ON quota_charge_occurrences(period_month, catalog_code);
CREATE INDEX qco_order_idx ON quota_charge_occurrences(order_code);

-- 结账证书（按月追加版本，永不覆盖）：晚到记录触发的再次结账生成新版本，
-- 旧版本及其当时的片目用量/依据哈希始终可查、可恢复。
CREATE TABLE settlement_closings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    period_month char(7) NOT NULL REFERENCES quota_months(period_month),
    version integer NOT NULL CHECK (version > 0),
    policy text NOT NULL,
    quota_units integer NOT NULL,
    charged_units integer NOT NULL,
    copy_lines integer NOT NULL,
    dedup_saved_units integer NOT NULL,
    late_order_count integer NOT NULL,
    report jsonb NOT NULL,
    basis_sha text NOT NULL CHECK (length(basis_sha) = 64),
    note text,
    closed_by text NOT NULL REFERENCES users(username),
    closed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (period_month, version)
);
CREATE INDEX closings_month_idx ON settlement_closings(period_month);
