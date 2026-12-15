"""Dedicated SQLite job consumer. Run exactly one worker per development database."""
import time
from app import create_app
from routes.common import job_work
from services.job_service import Job, JobRunner


def consume_one(db, service):
    job_id = db.claim_job()
    if not job_id:
        return False
    record = db.get_job(job_id)
    job = Job(record["kind"], db, job_id)
    job.external = True
    payload = record["payload"]
    JobRunner._run(job, job_work(service,payload["action"],payload))
    return True


if __name__ == "__main__":
    app = create_app({"EXTERNAL_WORKER":True})
    ext = app.extensions["yatra"]
    db = ext["db"]
    if db.mode != "sqlite":
        raise SystemExit("A persistent SQLite file is required.")
    db.interrupt_unfinished_jobs(preserve_queue=True)
    while True:
        if not consume_one(db, ext["trips"]):
            time.sleep(0.75)
