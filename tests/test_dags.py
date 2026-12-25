import os
import sys
from pathlib import Path

from airflow.models.dagbag import DagBag

DAGS = Path(__file__).resolve().parent.parent / "airflow" / "dags"
EXPECTED = {
    "analytics_marts": {"daily_tenant_metrics", "platform_daily", "tenant_overview", "hourly_activity"},
    "db_backup": {"pg_dump", "prune"},
    "data_retention": {"bot_data", "airflow_metadata"},
}


def check_bag() -> DagBag:
    bag = DagBag(str(DAGS))
    assert not bag.import_errors, bag.import_errors
    assert set(bag.dags) == set(EXPECTED), sorted(bag.dags)
    for dag_id, tasks in EXPECTED.items():
        dag = bag.dags[dag_id]
        assert {task.task_id for task in dag.tasks} == tasks, dag_id
        assert not dag.catchup and dag.max_active_runs == 1, dag_id
    print(f"OK {len(bag.dags)} DAGs import without errors")
    return bag


def run_marts(bag: DagBag) -> None:
    import psycopg2

    url = os.environ["AIRFLOW_CONN_DOBRIY_DB"]
    state = bag.dags["analytics_marts"].test().state
    assert str(state) in {"success", "DagRunState.SUCCESS"}, state
    with psycopg2.connect(url) as conn, conn.cursor() as cur:
        cur.execute("SELECT coalesce(sum(count), 0) FROM stats WHERE kind = 'join'")
        raw = cur.fetchone()[0]
        cur.execute("SELECT coalesce(sum(join_requests), 0) FROM analytics.daily_tenant_metrics")
        mart = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM tenants")
        tenants = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM analytics.tenant_overview")
        overview = cur.fetchone()[0]
    assert raw == mart and raw > 0, (raw, mart)
    assert tenants == overview and tenants > 0, (tenants, overview)
    print(f"OK analytics_marts ran: {mart} join requests and {overview} clients match the raw tables")


if __name__ == "__main__":
    dag_bag = check_bag()
    if "--run" in sys.argv:
        run_marts(dag_bag)
