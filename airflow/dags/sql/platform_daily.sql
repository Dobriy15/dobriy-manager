INSERT INTO analytics.platform_daily (
    day, tenants_total, tenants_active, join_requests, approved, left_channel, messages, moderation_actions,
    revenue_stars, payments, paying_clients, trial_clients, updated_at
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
    (
        SELECT coalesce(sum(p.stars), 0) FROM payments AS p
        WHERE p.refunded_at IS NULL AND to_timestamp(p.created_at)::date = d.day::date
    ),
    (
        SELECT count(*) FROM payments AS p
        WHERE p.refunded_at IS NULL AND p.stars > 0 AND to_timestamp(p.created_at)::date = d.day::date
    ),
    (
        SELECT count(*) FROM tenants AS t
        WHERE t.paid_until > extract(epoch FROM d.day + interval '1 day') AND t.paid_until >= t.trial_until
    ),
    (
        SELECT count(*) FROM tenants AS t
        WHERE t.trial_until > extract(epoch FROM d.day + interval '1 day') AND t.paid_until < t.trial_until
            AND t.created_at < extract(epoch FROM d.day + interval '1 day')
    ),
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
    revenue_stars = EXCLUDED.revenue_stars,
    payments = EXCLUDED.payments,
    paying_clients = EXCLUDED.paying_clients,
    trial_clients = EXCLUDED.trial_clients,
    updated_at = EXCLUDED.updated_at;
