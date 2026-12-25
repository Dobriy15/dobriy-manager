from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

BACKUP = """
set -euo pipefail
target="/backups/dobriy-{{ ts_nodash }}.dump"
pg_dump --format=custom --no-owner --file="$target.part" "$DOBRIY_PG_URL"
pg_restore --list "$target.part" > /dev/null
mv "$target.part" "$target"
echo "backup $(du -h "$target" | cut -f1) $target"
"""

PRUNE = """
set -euo pipefail
find /backups -name 'dobriy-*.dump' -mtime +{{ params.keep_days }} -print -delete
find /backups -name 'dobriy-*.part' -mmin +120 -print -delete
"""

with DAG(
    dag_id="db_backup",
    description="Daily pg_dump of the bot database, verified and rotated",
    schedule="17 3 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    params={"keep_days": 14},
    tags=["dobriy", "ops"],
) as dag:
    backup = BashOperator(task_id="pg_dump", bash_command=BACKUP)
    prune = BashOperator(task_id="prune", bash_command=PRUNE)

    backup >> prune
