#!/bin/sh
# Starts the file storage and makes Care's two buckets
silo server /data --address :9000 &
server=$!
trap 'kill $server' TERM INT
export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
until mc ls local > /dev/null 2>&1; do sleep 1; done
mc mb --ignore-existing local/patient-bucket local/facility-bucket
# Anyone can open a hospital's logo or a profile photo by its address, but not list them
cat > /tmp/policy.json <<'EOF'
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"AWS": ["*"]}, "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::facility-bucket/*"]}]}
EOF
mc anonymous set-json /tmp/policy.json local/facility-bucket
wait $server
