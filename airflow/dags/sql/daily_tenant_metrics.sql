INSERT INTO analytics.daily_tenant_metrics (
    tenant_id, day, join_requests, approved, approve_failed, welcome_failed, left_channel, net_growth,
    messages, active_users, chat_joins, chat_left, moderation_actions, mutes, updated_at
)
SELECT
    s.tenant_id,
    s.day::date,
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'join'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'approved'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'approve_failed'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'welcome_failed'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'left'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'approved'), 0)
        - coalesce(sum(s.count) FILTER (WHERE s.kind = 'left'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'grp_msg'), 0),
    coalesce(max(a.active_users), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'grp_join'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'grp_left'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind LIKE 'mod\_%' AND s.kind <> 'mod_mute'), 0),
    coalesce(sum(s.count) FILTER (WHERE s.kind = 'mod_mute'), 0),
    now()
FROM stats AS s
LEFT JOIN (
    SELECT tenant_id, day, count(*) AS active_users
    FROM activity
    WHERE day >= to_char(current_date - {{ params.lookback_days }}, 'YYYY-MM-DD')
    GROUP BY tenant_id, day
) AS a ON a.tenant_id = s.tenant_id AND a.day = s.day
WHERE s.day >= to_char(current_date - {{ params.lookback_days }}, 'YYYY-MM-DD')
GROUP BY s.tenant_id, s.day
ON CONFLICT (tenant_id, day) DO UPDATE SET
    join_requests = EXCLUDED.join_requests,
    approved = EXCLUDED.approved,
    approve_failed = EXCLUDED.approve_failed,
    welcome_failed = EXCLUDED.welcome_failed,
    left_channel = EXCLUDED.left_channel,
    net_growth = EXCLUDED.net_growth,
    messages = EXCLUDED.messages,
    active_users = EXCLUDED.active_users,
    chat_joins = EXCLUDED.chat_joins,
    chat_left = EXCLUDED.chat_left,
    moderation_actions = EXCLUDED.moderation_actions,
    mutes = EXCLUDED.mutes,
    updated_at = EXCLUDED.updated_at;
