"""Maven coordinates for the jars Spark needs beyond what pyspark ships.

Kept in its own module so the Dockerfile can resolve and cache them in an early layer.
The Delta jars are chosen by `delta.configure_spark_with_delta_pip` to match pyspark.
"""

import pyspark

# Must match the hadoop-client jars inside pyspark (see pyspark/jars/hadoop-client-api-*.jar).
HADOOP_VERSION = "3.5.0"

# Spark's own connectors are released with Spark, for its Scala version (2.13 since Spark 4).
SPARK_VERSION = pyspark.__version__
SCALA_VERSION = "2.13"

EXTRA_PACKAGES = [
    # hadoop-aws pulls in the AWS SDK v2 bundle as a compile dependency.
    f"org.apache.hadoop:hadoop-aws:{HADOOP_VERSION}",
    # The Kafka source and from_avro for the event stream (ADR-0008).
    f"org.apache.spark:spark-sql-kafka-0-10_{SCALA_VERSION}:{SPARK_VERSION}",
    f"org.apache.spark:spark-avro_{SCALA_VERSION}:{SPARK_VERSION}",
]
