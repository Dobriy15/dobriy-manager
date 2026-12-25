INSERT INTO analytics.platform_daily (
    day, tenants_total, tenants_active, join_requests, approved, left_channel, messages, moderation_actions, updated_at
)
SELECT
    d.day,
    (SELECT count(*) FROM tenants AS t WHERE to_timestamp(t.created_at)::date <= d.day),
    count(m.tenant_id) FILTER (WHERE m.join_requests + m.messages + m.moderation_actions > 0),
    coalesce(sum(m.join_requests), 0),
    coalesce(sum(m.approved), 0),
    coalesce(sum(m.left_channel), 0),
    coalesce(sum(m.messages), 0),
    coalesce(sum(m.moderation_actions), 0),
    now()
FROM generate_series(current_date - {{ params.lookback_days }}, current_date, interval '1 day') AS d (day)
LEFT JOIN analytics.daily_tenant_metrics AS m ON m.day = d.day::date
GROUP BY d.day
ON CONFLICT (day) DO UPDATE SET
    tenants_total = EXCLUDED.tenants_total,
    tenants_active = EXCLUDED.tenants_active,
    join_requests = EXCLUDED.join_requests,
    approved = EXCLUDED.approved,
    left_channel = EXCLUDED.left_channel,
    messages = EXCLUDED.messages,
    moderation_actions = EXCLUDED.moderation_actions,
    updated_at = EXCLUDED.updated_at;
