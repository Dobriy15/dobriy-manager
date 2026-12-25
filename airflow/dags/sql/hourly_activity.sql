INSERT INTO analytics.hourly_activity (tenant_id, hour, messages_30d, updated_at)
SELECT t.id, h.hour, coalesce(sum(x.count), 0), now()
FROM tenants AS t
CROSS JOIN generate_series(0, 23) AS h (hour)
LEFT JOIN hours AS x
    ON x.tenant_id = t.id AND x.hour = h.hour AND x.day > to_char(current_date - 30, 'YYYY-MM-DD')
GROUP BY t.id, h.hour
ON CONFLICT (tenant_id, hour) DO UPDATE SET
    messages_30d = EXCLUDED.messages_30d,
    updated_at = EXCLUDED.updated_at;
