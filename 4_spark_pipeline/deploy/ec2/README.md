# 在 EC2 上跑 GitPulse Spark

每台機器用同一份程式、同一個 `/data/gitpulse`。多台 EC2 要掛同一個 EFS，worker 才讀得到 bronze，也才寫得進 lake。

建議：1 台 master、2 台 worker，Amazon Linux 2023 或 Ubuntu 24.04，`t3.large`（8 GB）或更大，同一個 VPC、subnet、security group。

Security group 只開 SSH（22）給自己的 IP。同一個 security group 之間允許全部流量。不要把 7077、7078、8080 開放到 `0.0.0.0/0`。EFS 的 security group 允許這組機器連 2049。

## 每台機器

```bash
git clone <你的 repo> "$HOME/gitpulse"
cd "$HOME/gitpulse"
sudo bash 4_spark_pipeline/deploy/ec2/bootstrap.sh
sudo bash 4_spark_pipeline/deploy/ec2/mount-efs.sh fs-xxxx.efs.<region>.amazonaws.com
```

`bootstrap.sh` 會把程式同步到 `/opt/gitpulse/src`。之後拉了新程式，每台再跑一次 bootstrap。

8 GB 的機器可以先維持預設（worker 3g、executor 2g）。更大的機器在啟動前設定：

```bash
export SPARK_WORKER_CORES=4
export SPARK_WORKER_MEMORY=12g
export SPARK_EXECUTOR_MEMORY=8g
export SPARK_EXECUTOR_CORES=4
```

## Master

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/start-master.sh
```

記下印出的 `spark://<master 私有 IP>:7077`。Master UI 是 `http://<私有 IP>:8080`（從 VPC 裡開）。

## 每台 worker

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/start-worker.sh spark://<master 私有 IP>:7077
```

Master UI 裡看得到 worker 之後再送作業。

## 下載資料並計算

在 master 上：

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/fetch-hours.sh 6
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/run-catalog.sh \
  /data/gitpulse/bronze /data/gitpulse/lake spark://<master 私有 IP>:7077
```

每個 `.json.gz` 是一個 task。6 個小時檔會分給現有 worker。gzip 不能再切開，所以一台 worker 不會把同一個小時檔拆開。

增量更新：

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/run-incremental.sh \
  /data/gitpulse/bronze /data/gitpulse/lake spark://<master 私有 IP>:7077
```

## 效能測試

合成資料（4 小時、每小時 10000 筆，可改）：

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/run-bench.sh spark://<master 私有 IP>:7077
```

真實小時檔：

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/run-bench.sh spark://<master 私有 IP>:7077 \
  --bronze-root /data/gitpulse/bronze \
  --work-root /data/gitpulse/bench
```

結果寫在 `4_spark_pipeline/benchmarks/cluster_results.json`。Spark UI 是 `http://<master 私有 IP>:4040`。比較時用同一份 bronze，分別記錄 1 台和 2 台 worker 的 `median_full_seconds`。

停掉程序：

```bash
bash /opt/gitpulse/src/4_spark_pipeline/deploy/ec2/stop-spark.sh
```
