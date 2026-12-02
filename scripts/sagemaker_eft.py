"""EFT: entrenamiento y despliegue en AWS SageMaker (AIaaS), con costo y escalabilidad medidos.

1. Training Job (script mode, contenedor XGBoost 1.7 de AWS) con el mismo dataset de la EC2.
2. Endpoint Serverless con el modelo resultante; prueba de latencia (arranque en frío y en caliente) y de
   concurrencia (ráfaga en paralelo). El endpoint se borra siempre al terminar (no cobra por inactividad,
   pero no queremos recursos sueltos).
Resultados en results/aws/sagemaker_job.json y results/aws/sagemaker_endpoint.json (nada escrito a mano).

Uso:  AWS_PROFILE=escudo python scripts/sagemaker_eft.py [--skip-endpoint]
"""
import argparse
import concurrent.futures as cf
import io
import json
import statistics
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

import boto3
import botocore

REGION = "us-east-2"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "aws"
SRC = ROOT / "services" / "trainer" / "sagemaker"
# Imagen oficial de AWS (XGBoost 1.7-1) de us-east-2.
IMAGE = f"257758044811.dkr.ecr.{REGION}.amazonaws.com/sagemaker-xgboost:1.7-1"
# Las cuentas nuevas tienen cuota 0 para instancias de CPU de entrenamiento (se solicitó aumento en Service Quotas);
# la GPU más pequeña con cuota es ml.g5.xlarge: se usa solo como respaldo (XGBoost corre en CPU, hist).
TRAIN_TYPES = ["ml.m5.xlarge", "ml.m5.large", "ml.c5.xlarge", "ml.m4.xlarge", "ml.g5.xlarge"]
# Tarifas de lista aproximadas (USD): solo para ESTIMAR el costo; el costo real se contrasta en Billing.
PRICE_TRAIN_PER_HOUR = {"ml.m5.xlarge": 0.23, "ml.m5.large": 0.115, "ml.c5.xlarge": 0.204, "ml.m4.xlarge": 0.24, "ml.g5.xlarge": 1.408}
PRICE_SERVERLESS_PER_GB_SECOND = 0.00002
SERVERLESS_MEMORY_MB = 2048
SERVERLESS_CONCURRENCY = 5
NOW = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def clients():
    s = boto3.Session(profile_name="escudo", region_name=REGION)
    return s, s.client("sts"), s.client("s3"), s.client("sagemaker"), s.client("sagemaker-runtime")


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def build_source_tarball():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("train_sm.py", "inference.py"):
            tar.add(SRC / name, arcname=name)
    return buf.getvalue()


def train(sm, s3, bucket, role_arn):
    key = "sagemaker/sourcedir.tar.gz"
    s3.put_object(Bucket=bucket, Key=key, Body=build_source_tarball())
    submit_dir = f"s3://{bucket}/{key}"
    job = f"escudo-xgb-{NOW}"
    last_error = None
    for itype in TRAIN_TYPES:
        try:
            sm.create_training_job(
                TrainingJobName=job,
                RoleArn=role_arn,
                AlgorithmSpecification={"TrainingImage": IMAGE, "TrainingInputMode": "File"},
                HyperParameters={
                    "sagemaker_program": json.dumps("train_sm.py"),
                    "sagemaker_submit_directory": json.dumps(submit_dir),
                    "sagemaker_region": json.dumps(REGION),
                    "sagemaker_job_name": json.dumps(job),
                    "sagemaker_container_log_level": "20",
                },
                InputDataConfig=[{
                    "ChannelName": "train",
                    "DataSource": {"S3DataSource": {"S3DataType": "S3Prefix", "S3Uri": f"s3://{bucket}/raw/",
                                                    "S3DataDistributionType": "FullyReplicated"}},
                }],
                OutputDataConfig={"S3OutputPath": f"s3://{bucket}/sagemaker/output/"},
                ResourceConfig={"InstanceType": itype, "InstanceCount": 1, "VolumeSizeInGB": 10},
                StoppingCondition={"MaxRuntimeInSeconds": 1800},
                Tags=[{"Key": "Project", "Value": "escudo-digital"}],
            )
            print(f"training job {job} lanzado en {itype}")
            break
        except botocore.exceptions.ClientError as e:
            last_error = e
            if "ResourceLimitExceeded" in str(e) or "limit" in str(e).lower():
                print(f"{itype}: sin cuota ({e.response['Error']['Message'][:90]}); pruebo otro tipo")
                continue
            raise
    else:
        raise SystemExit(f"ningún tipo de instancia disponible: {last_error}")

    while True:
        d = sm.describe_training_job(TrainingJobName=job)
        status = d["TrainingJobStatus"]
        print("  estado:", status, d.get("SecondaryStatus", ""))
        if status in ("Completed", "Failed", "Stopped"):
            break
        time.sleep(20)
    if status != "Completed":
        raise SystemExit(f"el entrenamiento terminó {status}: {d.get('FailureReason', '')}")

    billable = d.get("BillableTimeInSeconds", d.get("TrainingTimeInSeconds", 0))
    metrics = {}
    try:
        body = s3.get_object(Bucket=bucket, Key=f"sagemaker/output/{job}/output/output.tar.gz")["Body"].read()
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
            metrics = json.load(tar.extractfile("metrics.json"))
    except Exception as e:  # metrics are a bonus; the job itself succeeded
        print("no pude leer metrics.json:", e)
    result = {
        "job_name": job,
        "instance_type": d["ResourceConfig"]["InstanceType"],
        "image": IMAGE,
        "status": status,
        "training_time_seconds": d.get("TrainingTimeInSeconds"),
        "billable_time_seconds": billable,
        "estimated_cost_usd": round(billable / 3600 * PRICE_TRAIN_PER_HOUR[d["ResourceConfig"]["InstanceType"]], 4),
        "cost_note": "estimado con tarifa de lista; el costo real se verifica en Billing",
        "model_artifact": d["ModelArtifacts"]["S3ModelArtifacts"],
        "metrics": metrics,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sagemaker_job.json").write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "metrics"}, indent=2))
    return result, submit_dir


def csv_rows(n_legit=60, n_fraud=10):
    import csv
    legit, fraud = [], []
    with open(ROOT / "data" / "creditcard.csv", newline="") as fh:
        r = csv.DictReader(fh)
        cols = [f"V{i}" for i in range(1, 29)] + ["Amount"]
        for row in r:
            line = ",".join(row[c] for c in cols)
            (fraud if row["Class"] == "1" else legit).append(line)
            if len(legit) >= n_legit and len(fraud) >= n_fraud:
                break
    return legit[:n_legit], fraud[:n_fraud]


def deploy_endpoint(sm, rt, role_arn, job_result, submit_dir):
    name = f"escudo-xgb-serverless-{NOW}"
    legit, fraud = csv_rows()
    created = []
    out = {"endpoint_name": name, "memory_mb": SERVERLESS_MEMORY_MB, "max_concurrency": SERVERLESS_CONCURRENCY}
    try:
        sm.create_model(
            ModelName=name, ExecutionRoleArn=role_arn,
            PrimaryContainer={"Image": IMAGE, "ModelDataUrl": job_result["model_artifact"], "Environment": {
                "SAGEMAKER_PROGRAM": "inference.py", "SAGEMAKER_SUBMIT_DIRECTORY": submit_dir,
                "SAGEMAKER_REGION": REGION}})
        created.append("model")
        sm.create_endpoint_config(
            EndpointConfigName=name,
            ProductionVariants=[{"VariantName": "AllTraffic", "ModelName": name, "ServerlessConfig": {
                "MemorySizeInMB": SERVERLESS_MEMORY_MB, "MaxConcurrency": SERVERLESS_CONCURRENCY}}])
        created.append("config")
        t0 = time.time()
        sm.create_endpoint(EndpointName=name, EndpointConfigName=name, Tags=[{"Key": "Project", "Value": "escudo-digital"}])
        created.append("endpoint")
        sm.get_waiter("endpoint_in_service").wait(EndpointName=name, WaiterConfig={"Delay": 15, "MaxAttempts": 60})
        out["time_to_in_service_seconds"] = round(time.time() - t0, 1)
        print("endpoint InService en", out["time_to_in_service_seconds"], "s")

        def call(line):
            t = time.perf_counter()
            resp = rt.invoke_endpoint(EndpointName=name, ContentType="text/csv", Accept="text/csv", Body=line)
            score = float(resp["Body"].read().decode().split(",")[0])
            return (time.perf_counter() - t) * 1000, score

        cold_ms, _ = call(legit[0])
        warm = [call(line) for line in legit[1:]]
        frauds = [call(line) for line in fraud]
        warm_ms = [m for m, _ in warm]
        out["cold_start_ms"] = round(cold_ms, 1)
        out["warm_latency_ms"] = {"n": len(warm_ms), "p50": round(pct(warm_ms, 0.5), 1),
                                  "p95": round(pct(warm_ms, 0.95), 1), "p99": round(pct(warm_ms, 0.99), 1)}
        out["scores"] = {"legit_mean": round(statistics.mean(s for _, s in warm), 4),
                         "fraud_mean": round(statistics.mean(s for _, s in frauds), 4)}

        # Ráfaga en paralelo (escalabilidad): 60 solicitudes, 10 hilos, tope de concurrencia 5.
        lines = (legit + fraud) * 1
        errors, lat = 0, []
        t1 = time.perf_counter()
        with cf.ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(call, line) for line in lines]
            for f in futures:
                try:
                    lat.append(f.result()[0])
                except Exception:
                    errors += 1
        burst_s = time.perf_counter() - t1
        out["burst"] = {"requests": len(lines), "threads": 10, "errors": errors, "seconds": round(burst_s, 2),
                        "throughput_rps": round(len(lat) / burst_s, 1),
                        "p50_ms": round(pct(lat, 0.5), 1) if lat else None, "p99_ms": round(pct(lat, 0.99), 1) if lat else None}
        compute_seconds = (sum(warm_ms) + sum(m for m, _ in frauds) + cold_ms + sum(lat)) / 1000
        out["estimated_cost_usd"] = round(compute_seconds * SERVERLESS_MEMORY_MB / 1024 * PRICE_SERVERLESS_PER_GB_SECOND, 5)
        out["cost_note"] = "estimado: segundos de cómputo medidos x GB x tarifa de lista; sin cargo por inactividad"
    finally:
        for kind in reversed(created):
            try:
                {"endpoint": sm.delete_endpoint, "config": sm.delete_endpoint_config, "model": sm.delete_model}[kind](
                    **{"endpoint": {"EndpointName": name}, "config": {"EndpointConfigName": name}, "model": {"ModelName": name}}[kind])
                print("borrado:", kind)
            except botocore.exceptions.ClientError as e:
                print("no pude borrar", kind, e)
        out["deleted_after_test"] = True
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sagemaker_endpoint.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-endpoint", action="store_true")
    args = ap.parse_args()
    session, sts, s3, sm, rt = clients()
    account = sts.get_caller_identity()["Account"]
    assert account == "913543474251", f"cuenta inesperada {account}: no es la del EFT"
    bucket = f"escudo-digital-{account}"
    role_arn = f"arn:aws:iam::{account}:role/escudo-sagemaker"
    job_result, submit_dir = train(sm, s3, bucket, role_arn)
    if not args.skip_endpoint:
        deploy_endpoint(sm, rt, role_arn, job_result, submit_dir)


if __name__ == "__main__":
    main()
