from datetime import datetime, timedelta
from pathlib import Path

from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
from airflow.sdk import DAG

CONN_ID = "dobriy_db"

with DAG(
    dag_id="analytics_marts",
    description="Builds the analytics schema used by the Grafana business dashboard",
    schedule="7 * * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    params={"lookback_days": 3},
    template_searchpath=str(Path(__file__).parent / "sql"),
    tags=["dobriy", "analytics"],
) as dag:
    daily = SQLExecuteQueryOperator(task_id="daily_tenant_metrics", conn_id=CONN_ID, sql="daily_tenant_metrics.sql")
    platform = SQLExecuteQueryOperator(task_id="platform_daily", conn_id=CONN_ID, sql="platform_daily.sql")
    overview = SQLExecuteQueryOperator(task_id="tenant_overview", conn_id=CONN_ID, sql="tenant_overview.sql")
    hourly = SQLExecuteQueryOperator(task_id="hourly_activity", conn_id=CONN_ID, sql="hourly_activity.sql")

    daily >> [platform, overview]
