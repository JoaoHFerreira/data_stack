"""Create the integration-test bucket (idempotent). Usage: python -I s3_bucket.py <endpoint> <bucket>"""

import sys

import boto3

endpoint, bucket = sys.argv[1], sys.argv[2]
s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1")
existing = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
if bucket not in existing:
    s3.create_bucket(Bucket=bucket)
print(f"bucket {bucket} ready at {endpoint}")
