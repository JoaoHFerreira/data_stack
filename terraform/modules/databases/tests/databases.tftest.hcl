mock_provider "aws" {
  source = "../../tests/mocks/aws"

  mock_resource "aws_db_instance" {
    defaults = {
      master_user_secret = [{ kms_key_id = "k", secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds!db-mock", secret_status = "active" }]
    }
  }
}

variables {
  project                    = "data-stack"
  environment                = "dev"
  vpc_id                     = "vpc-0123456789abcdef0"
  subnet_ids                 = ["subnet-a", "subnet-b"]
  allowed_security_group_ids = ["sg-eks"]
}

run "postgres_has_logical_replication" {
  command = apply

  assert {
    condition     = aws_db_parameter_group.this["commerce"].family == "postgres16" && aws_db_instance.this["commerce"].engine_version == "16"
    error_message = "commerce must be PostgreSQL 16"
  }

  assert {
    condition     = output.parameters["commerce"]["rds.logical_replication"] == "1" && output.parameters["commerce"]["rds.force_ssl"] == "1"
    error_message = "Postgres CDC needs rds.logical_replication=1 and TLS forced"
  }

  assert {
    condition     = !contains(keys(output.parameters["platform"]), "rds.logical_replication")
    error_message = "the platform DB does not need logical replication"
  }
}

run "mysql_has_row_binlog_full_image_and_gtid" {
  command = apply

  assert {
    condition     = aws_db_parameter_group.this["operations"].family == "mysql8.0"
    error_message = "operations must be MySQL 8.0"
  }

  assert {
    condition = (output.parameters["operations"]["binlog_format"] == "ROW" &&
      output.parameters["operations"]["binlog_row_image"] == "FULL" &&
      output.parameters["operations"]["gtid-mode"] == "ON" &&
    output.parameters["operations"]["enforce_gtid_consistency"] == "ON")
    error_message = "MySQL CDC needs binlog ROW/FULL and GTID"
  }

  assert {
    condition     = aws_db_instance.this["operations"].backup_retention_period >= 1
    error_message = "binlogs require automated backups"
  }
}

run "instances_are_private_encrypted_with_managed_passwords" {
  command = apply

  assert {
    condition = alltrue([for d in aws_db_instance.this :
      d.manage_master_user_password && d.storage_encrypted && !d.publicly_accessible &&
    d.iam_database_authentication_enabled && d.password == null])
    error_message = "managed passwords, encryption, private, IAM auth on every instance"
  }

  assert {
    condition     = aws_db_instance.this["commerce"].identifier == "data-stack-dev-commerce" && aws_db_instance.this["operations"].port == 3306
    error_message = "naming <project>-<env>-<source>"
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.db["commerce/sg-eks"].from_port == 5432 && aws_vpc_security_group_ingress_rule.db["operations/sg-eks"].from_port == 3306
    error_message = "each DB is reachable only on its port from the allowed SGs"
  }

  assert {
    condition     = alltrue([for d in aws_db_instance.this : !d.deletion_protection && d.skip_final_snapshot && !d.multi_az])
    error_message = "dev defaults: no deletion protection, single AZ"
  }
}

run "prod_settings" {
  command = apply
  variables {
    deletion_protection = true
    instances = {
      commerce = { engine = "postgres", database = "commerce", multi_az = true }
    }
  }

  assert {
    condition     = aws_db_instance.this["commerce"].deletion_protection && aws_db_instance.this["commerce"].multi_az && aws_db_instance.this["commerce"].final_snapshot_identifier == "data-stack-dev-commerce-final"
    error_message = "prod: deletion protection, multi-AZ and a final snapshot"
  }
}

run "rejects_unknown_engine" {
  command = plan
  variables {
    instances = { x = { engine = "oracle", database = "x" } }
  }
  expect_failures = [var.instances]
}
