#!/usr/bin/env bash
# Run from the checkout using bash in WSL2, with access to Docker.
set -euo pipefail
cd "$(dirname "$0")/../.."
K=(kubectl --context kind-sis4)
N=("${K[@]}" -n sis4)
case "${1:-status}" in
deploy)
  docker info >/dev/null
  if ! kind get clusters | grep -qx sis4; then
    kind create cluster --name sis4 --image kindest/node:v1.32.2 --wait 180s
  fi
  docker build -t blog-sis4:lab .
  kind load docker-image --name sis4 blog-sis4:lab
  "${K[@]}" apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.7.2/components.yaml
  # Local kind kubelet certificates are self-signed.
  if ! "${K[@]}" -n kube-system get deploy metrics-server -o yaml | grep -q kubelet-insecure-tls; then
    "${K[@]}" -n kube-system patch deploy metrics-server --type=json -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
  fi
  "${K[@]}" create ns sis4 --dry-run=client -o yaml | "${K[@]}" apply -f -
  if ! "${N[@]}" get secret blog-env >/dev/null 2>&1; then
    pw=$(openssl rand -hex 24)
    printf '%s\n' "PG_PASSWORD=$pw" "JWT_SECRET=$(openssl rand -hex 32)" \
      "DATABASE_URL=postgresql+asyncpg://blog:$pw@postgres/sis4_blog" \
      "DB_POOL_SIZE=5" "REDIS_URL=redis://redis:6379" "KAFKA_BOOTSTRAP=kafka:9092" |
      "${N[@]}" create secret generic blog-env --from-env-file=/dev/stdin
  fi
  "${N[@]}" apply -f deploy/sis4/data.yaml
  for state in postgres kafka; do "${N[@]}" rollout status statefulset/$state --timeout=8m; done
  "${N[@]}" exec kafka-0 -- /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
    --create --if-not-exists --topic blog.invalidations.v1 --partitions 1 --replication-factor 1
  "${N[@]}" apply -f deploy/sis4/init.yaml
  "${N[@]}" wait --for=condition=complete job/init-blog --timeout=5m
  "${N[@]}" apply -f deploy/sis4/app.yaml
  "${N[@]}" apply -f deploy/sis4/hpa.yaml
  "${N[@]}" rollout status deployment/api --timeout=3m
  "${K[@]}" -n kube-system rollout status deployment/metrics-server --timeout=3m
  for _ in {1..30}; do if "${N[@]}" top pod -l app=api | grep -q api-; then exit 0; fi; sleep 3; done
  echo "API CPU samples unavailable" >&2; exit 1
  ;;
status) "${N[@]}" get pods,hpa,pvc; "${N[@]}" top pods ;;
stop) kind delete cluster --name sis4 ;;
*) echo 'usage: bash deploy/sis4/lab.sh deploy|status|stop' >&2; exit 2 ;;
esac
