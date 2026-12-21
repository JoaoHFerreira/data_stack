from silver_spark.parquet_types import FooterTypes, classify, nanos_to_timestamp


def test_classify_annotations():
    types = FooterTypes()
    for name, annotation in [
        ("a", "TIMESTAMP(NANOS,true)"),
        ("b", "TIMESTAMP(NANOS,false)"),
        ("c", "TIMESTAMP(MICROS,true)"),
        ("u", "INTEGER(8,false)"),
        ("v", "INTEGER(64,false)"),
        ("s", "INTEGER(16,true)"),
        ("x", None),
        ("y", "STRING"),
    ]:
        classify(name, annotation, types)
    assert types.nanos == {"a", "b"}
    assert types.unsigned == {"u": "uint8", "v": "uint64"}


def test_nanos_conversion_rounds_with_integers():
    sql = nanos_to_timestamp("`t`")
    assert "DIV 1000" in sql and "+ 500" in sql and "/" not in sql
