"""Spark settings for a laptop session and an EC2 standalone cluster."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path


def is_local_master(master: str) -> bool:
    return master.strip().lower().startswith("local")


def pipeline_roots() -> tuple[Path, Path]:
    pipeline = Path(__file__).resolve().parents[1]
    return pipeline, pipeline / "ingestion"


def ensure_worker_pythonpath() -> str:
    """Put the catalog and ingestion packages on the worker import path."""
    pipeline, ingestion = pipeline_roots()
    required = [str(pipeline), str(ingestion)]
    current = [part for part in os.environ.get("PYTHONPATH", "").split(os.pathsep) if part]
    merged: list[str] = []
    for entry in required + current:
        if entry not in merged:
            merged.append(entry)
    pythonpath = os.pathsep.join(merged)
    os.environ["PYTHONPATH"] = pythonpath
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    os.environ.setdefault("PYSPARK_DRIVER_PYTHON", os.environ["PYSPARK_PYTHON"])
    return pythonpath


def spark_runtime_config(master: str, hadoop_bin: str) -> dict[str, str]:
    """Return Spark configs. Local mode stays on loopback for the unit tests."""
    local = is_local_master(master)
    shuffle = _env("SPARK_SHUFFLE_PARTITIONS") or ("4" if local else "8")
    ui = "false" if local else "true"
    ui_override = _env("SPARK_UI_ENABLED")
    if ui_override in {"0", "1"}:
        ui = "true" if ui_override == "1" else "false"
    config = {
        "spark.driver.extraLibraryPath": hadoop_bin,
        "spark.executor.extraLibraryPath": hadoop_bin,
        "spark.driver.host": "127.0.0.1" if local else _driver_host(),
        "spark.driver.bindAddress": "127.0.0.1" if local else "0.0.0.0",
        "spark.ui.enabled": ui,
        "spark.ui.showConsoleProgress": "false",
        "spark.sql.session.timeZone": "UTC",
        "spark.sql.shuffle.partitions": shuffle,
    }
    if local:
        return config

    pythonpath = ensure_worker_pythonpath()
    python_bin = os.environ.get("PYSPARK_PYTHON", sys.executable)
    config.update(
        {
            "spark.driver.port": _env("SPARK_DRIVER_PORT") or "7078",
            "spark.blockManager.port": _env("SPARK_BLOCKMANAGER_PORT") or "7079",
            "spark.port.maxRetries": "0",
            "spark.driver.memory": _env("SPARK_DRIVER_MEMORY") or "2g",
            "spark.executor.memory": _env("SPARK_EXECUTOR_MEMORY") or "2g",
            "spark.executor.cores": _env("SPARK_EXECUTOR_CORES") or "2",
            "spark.pyspark.python": python_bin,
            "spark.pyspark.driver.python": os.environ.get("PYSPARK_DRIVER_PYTHON", python_bin),
            "spark.executorEnv.PYTHONPATH": pythonpath,
            "spark.executorEnv.PYSPARK_PYTHON": python_bin,
            "spark.executorEnv.HADOOP_HOME": str(Path(hadoop_bin).resolve().parent),
            "spark.eventLog.enabled": "true",
            "spark.eventLog.dir": _event_log_dir().resolve().as_uri(),
        }
    )
    java_home = _env("JAVA_HOME")
    if java_home:
        config["spark.executorEnv.JAVA_HOME"] = java_home
    return config


def _driver_host() -> str:
    configured = _env("SPARK_DRIVER_HOST")
    if configured:
        return configured
    return _outbound_ip()


def _event_log_dir() -> Path:
    configured = _env("SPARK_EVENT_LOG_DIR")
    if configured:
        return Path(configured)
    return Path("/tmp/gitpulse-spark-events")


def _outbound_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()
