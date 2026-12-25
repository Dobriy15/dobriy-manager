from datetime import datetime, timedelta
from pathlib import Path

from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

AIRFLOW_CLEAN = """
before="$(date -u -d "-{{ params.airflow_days }} days" +%Y-%m-%dT%H:%M:%S+00:00)"
airflow db clean --clean-before-timestamp "$before" --skip-archive --yes
"""

with DAG(
    dag_id="data_retention",
    description="Removes raw per-user activity past its retention window and trims Airflow metadata",
    schedule="41 4 * * 0",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=10)},
    params={"activity_days": 180, "hours_days": 400, "strike_days": 7, "airflow_days": 30},
    template_searchpath=str(Path(__file__).parent / "sql"),
    tags=["dobriy", "ops"],
) as dag:
    bot_data = SQLExecuteQueryOperator(
        task_id="bot_data", conn_id="dobriy_db", sql="retention.sql", split_statements=True
    )
    airflow_metadata = BashOperator(task_id="airflow_metadata", bash_command=AIRFLOW_CLEAN)
