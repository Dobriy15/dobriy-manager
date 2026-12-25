INSERT INTO analytics.tenant_overview (
    tenant_id, owner_id, channel_title, group_title, created_at, lang, bot_enabled, join_requests_30d,
    approved_30d, left_channel_30d, messages_30d, moderation_actions_30d, last_activity_day, updated_at
)
SELECT
    t.id,
    t.owner_id,
    (SELECT c.title FROM chats AS c WHERE c.tenant_id = t.id AND c.kind = 'channel' LIMIT 1),
    (SELECT c.title FROM chats AS c WHERE c.tenant_id = t.id AND c.kind = 'group' LIMIT 1),
    to_timestamp(t.created_at),
    coalesce((SELECT s.value FROM settings AS s WHERE s.tenant_id = t.id AND s.key = 'lang'), 'en'),
    coalesce((SELECT s.value FROM settings AS s WHERE s.tenant_id = t.id AND s.key = 'bot_enabled'), '1') = '1',
    coalesce(sum(m.join_requests), 0),
    coalesce(sum(m.approved), 0),
    coalesce(sum(m.left_channel), 0),
    coalesce(sum(m.messages), 0),
    coalesce(sum(m.moderation_actions), 0),
    (SELECT max(day) FROM analytics.daily_tenant_metrics AS l WHERE l.tenant_id = t.id),
    now()
FROM tenants AS t
LEFT JOIN analytics.daily_tenant_metrics AS m ON m.tenant_id = t.id AND m.day > current_date - 30
GROUP BY t.id
ON CONFLICT (tenant_id) DO UPDATE SET
    owner_id = EXCLUDED.owner_id,
    channel_title = EXCLUDED.channel_title,
    group_title = EXCLUDED.group_title,
    created_at = EXCLUDED.created_at,
    lang = EXCLUDED.lang,
    bot_enabled = EXCLUDED.bot_enabled,
    join_requests_30d = EXCLUDED.join_requests_30d,
    approved_30d = EXCLUDED.approved_30d,
    left_channel_30d = EXCLUDED.left_channel_30d,
    messages_30d = EXCLUDED.messages_30d,
    moderation_actions_30d = EXCLUDED.moderation_actions_30d,
    last_activity_day = EXCLUDED.last_activity_day,
    updated_at = EXCLUDED.updated_at;
