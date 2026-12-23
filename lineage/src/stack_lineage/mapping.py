"""Which bronze column each silver column comes from, as far as it is proven."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.model import Column
from stack_lineage.specs import AUDIT_COLUMNS, BRONZE_METADATA, INGESTED_AT, ResultColumn, SilverJob

_METADATA_TYPES = {name: "timestamp" if name == INGESTED_AT else "string" for name in BRONZE_METADATA}


class ColumnMapping:
    """``sources`` maps a silver name to its bronze column, in output order when complete.

    ``metadata`` lists the bronze metadata columns that exist, or is None when that is not known.
    ``bronze`` holds every bronze column, or is None.
    """

    def __init__(
        self,
        job: SilverJob,
        sources: Mapping[str, Column],
        metadata: Sequence[str] | None,
        bronze: Sequence[Column] | None = None,
        missing_reason: str | None = None,
    ):
        self._job = job
        self.sources = dict(sources)
        self.metadata = None if metadata is None else tuple(metadata)
        self.bronze = None if bronze is None else tuple(bronze)
        self.missing_reason = missing_reason
        self._raw_types: Mapping[str, str] = {}

    @classmethod
    def from_result(cls, job: SilverJob, written: Sequence[ResultColumn]) -> ColumnMapping:
        """The result line names the bronze column itself; the job must agree with it.

        Its type is the one in silver, so it does not tell what a column was before it was cast.
        """
        sources = {}
        for item in written:
            name = item.column.name
            if name in AUDIT_COLUMNS:
                continue
            if item.source is None or job.silver_name(item.source) != name:
                raise LineageError(f"column {name} of the result line does not match the job's renames")
            sources[name] = Column(item.source, None if name in job.cast else item.column.type)
        names = {item.column.name for item in written}
        metadata = [name for name in BRONZE_METADATA if name in names] if job.keeps_lineage else None
        return cls(job, sources, metadata)

    @classmethod
    def from_bronze(cls, job: SilverJob, bronze: Sequence[Column]) -> ColumnMapping:
        """From the columns of the bronze files, hive partition columns included."""
        by_name = {column.name: column for column in bronze}
        missing = [n for n in (*(job.select or ()), *job.exclude, *job.rename) if n not in by_name]
        if missing:
            raise LineageError(
                f"the job names bronze column {missing[0]}, which the bronze files do not have"
            )
        dropped = {*job.exclude, *BRONZE_METADATA}
        kept = [c for c in bronze if c.name not in dropped] if job.select is None else None
        columns = kept if kept is not None else [by_name[name] for name in job.select or ()]
        metadata = [name for name in BRONZE_METADATA if name in by_name]
        return cls(job, _renamed(job, columns), metadata, bronze)

    @classmethod
    def from_job(cls, job: SilverJob, bronze_has_metadata: bool | None = None) -> ColumnMapping:
        """From the job alone: complete with ``select``, else only the columns the job names."""
        metadata = {None: None, True: BRONZE_METADATA, False: ()}[bronze_has_metadata]
        if job.select is not None:
            return cls(job, _renamed(job, [Column(name) for name in job.select]), metadata)
        reason = "the job has no `select`, and neither a result line nor the bronze files were given"
        listed = [name for names in job.cleaning.values() for name in names or ()]
        sources = {}
        for name in dict.fromkeys([*job.rename.values(), *job.cast, *job.defaults, *listed]):
            try:
                sources[name] = _origin_from_job(job, name)
            except UnresolvedError:
                continue
        return cls(job, sources, metadata, missing_reason=reason)

    def add_types(self, raw_types: Mapping[str, str]) -> None:
        """The types of bronze columns, by their bronze name, for the ones whose type is still unknown."""
        self._raw_types = raw_types
        self.sources = {name: self._typed(column) for name, column in self.sources.items()}

    def _typed(self, column: Column) -> Column:
        return replace(column, type=self._raw_types.get(column.name)) if column.type is None else column

    @property
    def is_complete(self) -> bool:
        return self.missing_reason is None

    def origin(self, silver_name: str) -> Column:
        """Raises :class:`UnresolvedError` when the bronze column is not proven."""
        if silver_name in _METADATA_TYPES:
            if self.metadata is not None and silver_name not in self.metadata:
                raise UnresolvedError(f"`{silver_name}` is not in bronze")
            return Column(silver_name, _METADATA_TYPES[silver_name])
        if silver_name in self.sources:
            return self.sources[silver_name]
        if self.is_complete:
            raise UnresolvedError(f"`{silver_name}` is not a column of the dataset")
        return self._typed(_origin_from_job(self._job, silver_name))

    def silver_names(self) -> frozenset[str] | None:
        """Every column a silver expression can use, None when some are not known."""
        return frozenset([*self.sources, *BRONZE_METADATA]) if self.is_complete else None

    def bronze_names(self) -> frozenset[str] | None:
        return None if self.bronze is None else frozenset(column.name for column in self.bronze)


def _renamed(job: SilverJob, columns: Iterable[Column]) -> dict[str, Column]:
    sources: dict[str, Column] = {}
    for column in columns:
        name = job.silver_name(column.name)
        if name in sources:
            raise LineageError(f"{sources[name].name} and {column.name} both become {name}")
        sources[name] = column
    return sources


def _origin_from_job(job: SilverJob, silver_name: str) -> Column:
    original = next((old for old, new in job.rename.items() if new == silver_name), None)
    if original is not None:
        return Column(original)
    if job.snake_case:
        raise UnresolvedError(f"`{silver_name}` was made by snake_case: its bronze name is not in the job")
    if silver_name in job.rename or silver_name in job.exclude:
        raise UnresolvedError(f"the job removes or renames `{silver_name}`")
    return Column(silver_name)
