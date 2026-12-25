DELETE FROM activity WHERE day < to_char(current_date - {{ params.activity_days }}, 'YYYY-MM-DD');
DELETE FROM violators WHERE day < to_char(current_date - {{ params.activity_days }}, 'YYYY-MM-DD');
DELETE FROM hours WHERE day < to_char(current_date - {{ params.hours_days }}, 'YYYY-MM-DD');
DELETE FROM strikes WHERE at < extract(epoch FROM now()) - {{ params.strike_days }} * 86400;
DELETE FROM cleanup WHERE delete_at < extract(epoch FROM now()) - 86400;
