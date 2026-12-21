import re
import sys
from datetime import date, datetime, timedelta

import pandas as pd

from psr.lakehouse.connector import connector
from psr.lakehouse.exceptions import LakehouseError
from psr.lakehouse.metadata import get_model_name

DEFAULT_OUTPUT_TIMEZONE = "America/Sao_Paulo"


class Client:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def _build_query_data(self, model_name: str, columns: list[str]) -> list[str]:
        """Build query_data list with Model.column format."""
        return [f"{model_name}.{col}" for col in columns]

    def _build_query_filters(
        self,
        model_name: str,
        filters: dict | None,
        start_reference_date: str | None,
        end_reference_date: str | None,
    ) -> list[dict] | None:
        """Build query_filters list from parameters."""
        query_filters = []

        if filters:
            for col, value in filters.items():
                if value is None:
                    continue
                if isinstance(value, (list, tuple, set)):
                    if not value:
                        raise LakehouseError(f"Filter for column '{col}' received an empty list.")
                    query_filters.append(
                        {
                            "column": f"{model_name}.{col}",
                            "value": [str(item) for item in value],
                            "operator": "in",
                        }
                    )
                else:
                    query_filters.append(
                        {
                            "column": f"{model_name}.{col}",
                            "value": str(value),
                            "operator": "=",
                        }
                    )

        if start_reference_date:
            query_filters.append(
                {
                    "column": f"{model_name}.reference_date",
                    "value": start_reference_date,
                    "operator": ">=",
                }
            )

        if end_reference_date:
            next_day = datetime.strptime(end_reference_date, "%Y-%m-%d") + timedelta(days=1)
            query_filters.append(
                {
                    "column": f"{model_name}.reference_date",
                    "value": next_day.strftime("%Y-%m-%d"),
                    "operator": "<",
                }
            )

        return query_filters if query_filters else None

    def _build_group_by(
        self,
        model_name: str,
        group_by: list[str] | None,
        aggregation_method: str | None,
        datetime_granularity: str | None = None,
    ) -> dict | None:
        """Build group_by clause."""
        if not group_by or not aggregation_method:
            return None

        return {
            "group_by_clause": [f"{model_name}.{col}" for col in group_by],
            "default_aggregation_method": aggregation_method,
            "datetime_granularity": datetime_granularity,
        }

    def _build_order_by(
        self,
        model_name: str,
        order_by: list[dict] | None,
    ) -> list[dict] | None:
        """Build order_by clause."""
        if not order_by:
            return None

        return [
            {
                "column": f"{model_name}.{item['column']}",
                "direction": item["direction"],
            }
            for item in order_by
        ]

    def _build_joins(
        self,
        joins: list[dict] | None,
    ) -> list[dict] | None:
        """Build joins clause."""
        if not joins:
            return None

        return joins

    def _fetch_all_pages(
        self, json_body: dict, page_size: int = 10000, timeout: int = 600
    ) -> tuple[list[str] | None, list]:
        """Fetch all pages of results.

        Requests the columnar response format and returns (columns, rows). When the
        server predates the columnar format and returns records, columns is None and
        rows is the list of record dicts.
        """
        columns = None
        all_rows = []
        params = {"page_size": page_size, "response_format": "columnar"}

        while True:
            response = connector.post("/query/", json_body, params=params, timeout=timeout)
            data = response["data"]
            if isinstance(data, list):
                all_rows.extend(data)
            else:
                if columns is None:
                    columns = data["columns"]
                all_rows.extend(data["rows"])

            pagination = response["pagination"]
            if pagination.get("quota_exhausted"):
                # This page spent the last of the weekly row quota, cut to what
                # was left or ending on it exactly, and the next request would be
                # a 429. Returning what arrived is more useful than raising and
                # discarding it; the rows are the first N of the full result, so
                # nothing in the middle is missing.
                # Printed rather than warned, so a notebook shows it without a file:line prefix.
                print(
                    f"psr-lakehouse: your plan's weekly row quota is used up; returning the "
                    f"first {len(all_rows):,} rows of a longer result.\n"
                    "               usage() shows the quota; the error on your next query "
                    "says when it frees.",
                    file=sys.stderr,
                )
                break
            if not pagination["has_next"]:
                break
            if pagination.get("next_cursor"):
                # The next page starts right after this one's last row, so it costs
                # what page 1 did and a row written meanwhile cannot shift it.
                params = {**params, "cursor": pagination["next_cursor"]}
            else:
                # A server that predates cursors.
                params = {**params, "page": params.get("page", 1) + 1}

        return columns, all_rows

    def fetch_dataframe(
        self,
        table_name: str,
        data_columns: list[str] | None = None,
        filters: dict | None = None,
        start_reference_date: str | None = None,
        end_reference_date: str | None = None,
        group_by: list[str] | None = None,
        datetime_granularity: str | None = None,
        order_by: list[dict] | None = None,
        aggregation_method: str | None = None,
        joins: list[dict] | None = None,
        latest_only: bool = True,
        output_timezone: str = DEFAULT_OUTPUT_TIMEZONE,
        page_size: int = 10000,
        timeout: int = 600,
    ) -> pd.DataFrame:
        """
        Fetch data from the API and return as a pandas DataFrame.

        Args:
            table_name: Name of the table to query (e.g., "ccee_spot_price")
            data_columns: Optional columns to fetch. If not provided, all columns will be fetched.
            filters: Optional dict of column: value filters. A scalar value filters by
                equality; a list of values filters with an SQL IN clause
                (e.g., {"subsystem": ["NORTH", "SOUTH"]})
            start_reference_date: Optional start date filter (inclusive)
            end_reference_date: Optional end date filter (inclusive)
            group_by: Optional list of columns to group by
            datetime_granularity: Optional datetime granularity for grouping ("hour", "day", "month" or "year") - only applicable if group_by is set
            order_by: Optional list of dicts with "column" and "direction" keys for ordering results (e.g., [{"column": "reference_date", "direction": "desc"}])
            aggregation_method: Aggregation method (sum, avg, min, max) - required if group_by is set
            joins: Optional list of dicts with "join_model", "join_filters" and "is_outer_join" keys for joining other tables
            latest_only: If True (default), each table is deduplicated server-side to the latest
                non-deleted version of each datapoint. Set to False to return the full version
                history, including superseded and soft-deleted rows. Note: for tables whose
                versioning constraint spans all data fields (ONS registry-source and
                versioned-metadata tables), dedup is currently a no-op and duplicates may still
                be returned (lakehouse_server issue #427).
            output_timezone: Timezone for datetime output (default: "America/Sao_Paulo")
            page_size: Number of records per page for API pagination (default: 10000)
            timeout: Timeout in seconds for API requests (default: 600)

        Returns:
            pandas DataFrame with the query results
        """
        # Validate group_by and aggregation_method
        if bool(group_by) ^ bool(aggregation_method is not None):
            raise LakehouseError("Both 'group_by' and 'aggregation_method' must be provided together.")

        if aggregation_method and aggregation_method not in ["", "sum", "avg", "min", "max"]:
            raise LakehouseError(
                f"Unsupported aggregation method '{aggregation_method}'. Supported: '', 'sum', 'avg', 'min', 'max'."
            )

        # Convert table name to model name
        model_name = get_model_name(table_name)

        # Combine all columns, ensuring no duplicates
        if group_by and data_columns:
            all_columns = list(dict.fromkeys(group_by + data_columns))
        elif group_by:
            all_columns = group_by
        elif data_columns:
            all_columns = data_columns
        else:
            # The server rejects an empty `query_data` and fails on a bare model name,
            # so request every column explicitly.
            all_columns = self.get_table_columns(table_name)

        # Build JSON request body
        json_body = {
            "query_data": self._build_query_data(model_name, all_columns),
            "latest_only": latest_only,
            "output_timezone": output_timezone,
        }

        # Add optional fields
        query_filters = self._build_query_filters(model_name, filters, start_reference_date, end_reference_date)
        if query_filters:
            json_body["query_filters"] = query_filters

        group_by_clause = self._build_group_by(model_name, group_by, aggregation_method, datetime_granularity)
        if group_by_clause:
            json_body["group_by"] = group_by_clause

        order_by_clause = self._build_order_by(model_name, order_by)
        if order_by_clause:
            json_body["order_by"] = order_by_clause

        joins_clause = self._build_joins(joins)
        if joins_clause:
            json_body["joins"] = joins_clause

        return self.fetch_dataframe_from_query(json_body, page_size=page_size, timeout=timeout)

    def fetch_dataframe_from_query(
        self, json_body: dict, page_size: int = 10000, timeout: int | None = 600
    ) -> pd.DataFrame:
        """
        Fetch data from the API using a custom query JSON body and return as a pandas DataFrame.

        Applies the same defaults as `fetch_dataframe` when the caller omits them:
        `latest_only` True (only the latest non-deleted version of each datapoint) and
        `output_timezone` "America/Sao_Paulo". Pass the keys explicitly to opt out.

        Args:
            json_body: JSON request body for the query
            page_size: Number of records per page for API pagination (default: 10000)
            timeout: Timeout in seconds for API requests (default: 600)

        Returns:
            pandas DataFrame with the query results
        """
        json_body = {
            "latest_only": True,
            "output_timezone": DEFAULT_OUTPUT_TIMEZONE,
            **json_body,
        }

        columns, rows = self._fetch_all_pages(json_body, page_size=page_size, timeout=timeout)
        df = pd.DataFrame(rows, columns=columns) if columns is not None else pd.DataFrame(rows)

        for col in [col for col in df.columns if col.endswith("reference_date")]:
            # utc=True reads a column whose offsets differ across a clock change.
            parsed = pd.to_datetime(df[col], format="ISO8601", utc=True)
            # A plain date has no time and no offset: keep it naive rather than shift it into a zone.
            is_datetime = df[col].astype("string").str.contains("T").any()
            df[col] = parsed.dt.tz_convert((json_body["output_timezone"] or "UTC") if is_datetime else None)

        return df

    def fetch_registry(
        self, source: str, current_relations_only: bool = True, page_size: int = 10000, timeout: int = 600
    ) -> "Registry":
        """
        Load a PSR registry: its entities, their names, every code they have had and the relations between them.

        A registry (psr_ons_entity, psr_ons_identifier, psr_ons_label, psr_ons_relation) is a graph:
        generators, plant sets, substations, companies... and the relations between them. This loads
        it whole in two queries (about 46k rows for the ONS), so everything after is local:

            reg = client.fetch_registry("ons")
            reg.list_entity_kinds()                       # "generator", "plant_set", ...
            generators = reg.get_entities("generator")   # one row per generator, with its codes
            reg.get_relations(generators.entity_id, "plant_set_member")   # each generator's plant set
            reg.fetch_names(1234)                                        # every name it has had (a query)

        For a one-off lookup, query a table instead, e.g.
        fetch_dataframe("psr_ons_identifier", filters={"value": "PRIT60"}).

        Args:
            source: The registry, e.g. "ons" for the psr_ons_* tables. list_registries() lists them.
            current_relations_only: If True (default), only the relations the source still
                publishes; a generator keeps a relation to every set it has been in. Codes are
                always loaded in full, old ones too; old names come from Registry.fetch_names().
            page_size: Number of records per page for API pagination (default: 10000)
            timeout: Timeout in seconds for API requests (default: 600)

        Returns:
            Registry
        """
        if str(source).lower() not in (registries := self.list_registries()):
            raise LakehouseError(
                f"No registry {source!r} is available to you. list_registries() gives the ones you can load: "
                f"{', '.join(registries)}."
            )
        entity, label, identifier = (
            get_model_name(f"psr_{source}_{table}") for table in ("entity", "label", "identifier")
        )
        # One row per code an entity has carried, old ones too; an entity with none keeps one row.
        df = self.fetch_dataframe_from_query(
            {
                "query_data": [
                    f"{entity}.id",
                    f"{entity}.kind",
                    f"{label}.value",
                    f"{identifier}.kind",
                    f"{identifier}.value",
                    f"{identifier}.is_preferred",
                ],
                "joins": [
                    _preferred_join(label, f"{entity}.id"),
                    {
                        "join_model": identifier,
                        "is_outer_join": True,
                        "join_filters": [
                            {"column": f"{entity}.id", "value": f"{identifier}.entity_id", "operator": "="}
                        ],
                    },
                ],
            },
            page_size=page_size,
            timeout=timeout,
        ).rename(
            columns={
                f"{entity}.id": "entity_id",
                f"{entity}.kind": "entity_kind",
                f"{label}.value": "name",
                f"{identifier}.kind": "identifier_kind",
                f"{identifier}.value": "identifier",
                f"{identifier}.is_preferred": "is_preferred",
            }
        )
        # Kinds in lower case, the way get_entities() and get_relations() take them.
        df["entity_kind"] = df["entity_kind"].str.lower()
        df["identifier_kind"] = df["identifier_kind"].str.lower()
        entities = (
            df[["entity_id", "entity_kind", "name"]]
            .drop_duplicates("entity_id")
            .sort_values("entity_id", ignore_index=True)
        )
        identifiers = df.dropna(subset=["identifier"]).astype({"is_preferred": bool}).reset_index(drop=True)

        relations = self.fetch_dataframe(
            f"psr_{source}_relation",
            data_columns=["kind", "parent_id", "child_id", "is_current"],
            filters={"is_current": "true"} if current_relations_only else None,
            page_size=page_size,
            timeout=timeout,
        )
        relations.columns = [column.split(".")[-1] for column in relations.columns]
        relations = relations.rename(columns={"kind": "relation_kind"})
        relations["relation_kind"] = relations["relation_kind"].str.lower()
        return Registry(source, entities, identifiers, relations)

    def last_updated(self, table_name: str, since: str | date, until: str | date) -> pd.DataFrame:
        """
        List each day between `since` and `until` holding data in a table, with when it was last written.

        Call this before fetching the days, not after: a write landing in between would show
        here but not in your data, and would never be fetched again.

        Keep `last_updated_at` for each day you fetched, and fetch a day again when it changes:
        it has a revised value, a new datapoint or a deleted one since. Compare with this value,
        not with when you fetched: rows are stamped before they are committed.

        A day is one of the column `df.attrs["column"]` (not always `reference_date`), cut in
        the table's zone `df.attrs["timezone"]`. Fetch it again on that column and in that zone
        (`output_timezone`), or its edges move by hours.

        Each day returned counts as one row towards the weekly row quota. If the quota runs out
        partway through a long range this raises rather than return part of it, since a day left
        out would look unchanged.

        Args:
            table_name: Name of the table (e.g., "ons_power_plant_hourly_generation")
            since: First day to look at, inclusive (e.g., "2025-10-01")
            until: Last day to look at, inclusive (e.g., "2025-10-31")

        Returns:
            pandas DataFrame with one row per day holding data, sorted by date: `date` (when the
            day starts in the table's zone, 01:00 where the clocks skip midnight; naive for a table
            of plain dates) and `last_updated_at` (UTC). Days without data are left out.

        Raises:
            LakehouseError: If `since` is after `until`, if the table does not exist or is not in
                your plan, if the weekly row quota runs out, or if the table has no days to track
                (no date in its key, or each publication replaces it whole).
        """
        since, until = pd.Timestamp(since).date(), pd.Timestamp(until).date()
        if since > until:
            raise LakehouseError(f"'since' ({since}) is after 'until' ({until}).")

        endpoint = f"/query/last-updated/{get_model_name(table_name)}"
        days = []
        # The API answers at most 90 days per call.
        for start in pd.date_range(since, until, freq="90D").date:
            end = min(start + timedelta(days=89), until)
            response = connector.get(endpoint, params={"since": start.isoformat(), "until": end.isoformat()})
            # The server can answer a day past `until`, which the next call answers again: keep only
            # the days asked for, so none is out of range or listed twice.
            days.extend(day for day in response["days"] if start.isoformat() <= day["date"][:10] <= end.isoformat())

        df = pd.DataFrame(days, columns=["date", "last_updated_at"])
        # utc=True reads days whose offsets differ across a clock change; tz_convert(None) leaves
        # a table of plain dates, with no zone, naive.
        df["date"] = pd.to_datetime(df["date"], format="ISO8601", utc=True).dt.tz_convert(response["timezone"])
        df["last_updated_at"] = pd.to_datetime(df["last_updated_at"], format="ISO8601", utc=True)
        df.attrs = {"column": response["column"], "timezone": response["timezone"]}
        return df

    def _fetch_openapi_schema(self) -> dict:
        """Fetch OpenAPI schema from the API."""
        return connector.get("/openapi.json")["components"]["schemas"]

    def _get_enum_values(self, enum_reference: dict, defs: dict | None = None) -> list[str]:
        """Get enum values from OpenAPI schema."""
        ref = enum_reference["$ref"]

        # Handle local $defs references (e.g., #/$defs/Subsystem)
        defs_match = re.findall(r"^#/\$defs/(.+)$", ref)
        if defs_match and defs:
            enum_name = defs_match[0]
            if enum_name in defs and "enum" in defs[enum_name]:
                return defs[enum_name]["enum"]
            return []

        # Handle component schema references (e.g., #/components/schemas/Subsystem)
        schemas_match = re.findall(r"^#/components/schemas/(.+)$", ref)
        if not schemas_match:
            return []
        schemas = self._fetch_openapi_schema()
        enum_name = schemas_match[0]
        if enum_name not in schemas or "enum" not in schemas[enum_name]:
            return []
        return schemas[enum_name]["enum"]

    def get_schema(self, table_name: str) -> dict:
        """Get clean schema for a given table."""
        table_name = get_model_name(table_name)
        schemas = self._fetch_openapi_schema()
        model_schema = schemas.get(table_name)
        if model_schema is None:
            # The schema lists only the tables in the caller's plan.
            raise LakehouseError(
                f"No table named {table_name} is available to you. list_tables() lists the tables your plan includes."
            )
        properties = model_schema["properties"]
        defs = model_schema.get("$defs", {})

        # Build clean schema
        clean_schema = {}
        for key, value in properties.items():
            field_info = {
                "type": self._extract_type(value),
                "nullable": self._is_nullable(value),
            }

            # Add description if present
            if "description" in value:
                field_info["description"] = value["description"]

            # Add title if present
            if "title" in value:
                field_info["title"] = value["title"]

            # Add format if present (e.g., date-time)
            if "format" in value:
                field_info["format"] = value["format"]

            # Handle enum values
            enum_values = None
            if "$ref" in value:
                enum_values = self._get_enum_values(value, defs)
            elif "anyOf" in value:
                for item in value["anyOf"]:
                    if "$ref" in item:
                        enum_values = self._get_enum_values(item, defs)
                        break
            elif "allOf" in value:
                for item in value["allOf"]:
                    if "$ref" in item:
                        enum_values = self._get_enum_values(item, defs)
                        break

            if enum_values:
                field_info["type"] = "enum"
                field_info["enum_values"] = enum_values

            clean_schema[key] = field_info

        return clean_schema

    def _extract_type(self, value: dict) -> str:
        """Extract the primary type from a field definition."""
        if "type" in value:
            return value["type"]
        elif "anyOf" in value:
            # Get first non-null type
            for item in value["anyOf"]:
                if item.get("type") != "null":
                    return item.get("type", "unknown")
            return "null"
        return "unknown"

    def _is_nullable(self, value: dict) -> bool:
        """Check if a field is nullable."""
        if "anyOf" in value:
            return any(item.get("type") == "null" for item in value["anyOf"])
        return False

    def list_tables(self) -> list[str]:
        """List all available tables in Lakehouse."""
        schemas = self._fetch_openapi_schema()

        # Filter out non-table schemas
        table_names = []
        for key, schema in schemas.items():
            # Skip enums (they have 'enum' field instead of 'properties')
            if "enum" in schema:
                continue

            # Skip schemas without properties
            if "properties" not in schema:
                continue

            # Check if it's a database model by looking for common model fields
            properties = schema.get("properties", {})

            # Database models typically have these fields
            has_model_fields = any(field in properties for field in ["id", "updated_at", "deleted_at"])

            # If it has model fields, it's likely a table
            if has_model_fields:
                table_names.append(key)

        return sorted(table_names)

    def list_registries(self) -> list[str]:
        """List the registries fetch_registry() can load, e.g. ["ons"]: one per psr_<source>_entity table."""
        return sorted(m[1].lower() for table in self.list_tables() if (m := re.fullmatch(r"PSR([A-Z]+)Entity", table)))

    def get_table_columns(self, table_name: str) -> list[str]:
        """Get list of columns for a given table."""
        schema = self.get_schema(table_name)
        return list(schema.keys())


class Registry:
    """
    A PSR registry as it is now, loaded whole by Client.fetch_registry. Everything here is local
    except fetch_names(), which queries the API.

    Attributes:
        identifier_table: One row per code an entity has carried: `entity_id`, `entity_kind`,
            `name`, `identifier_kind`, `identifier` and `is_preferred` (the code the entity goes by
            now). A code may belong to several entities: a CEG shared by two generators, or an
            ons_id shared by a generator and its reservoir.
        relation_table: One row per relation: `relation_kind`, `parent_id`, `child_id` and
            `is_current`.
    """

    def __init__(
        self, source: str, entities: pd.DataFrame, identifier_table: pd.DataFrame, relation_table: pd.DataFrame
    ):
        self._source = source
        self._entities = entities
        self.identifier_table = identifier_table
        self.relation_table = relation_table

    def list_entity_kinds(self) -> list[str]:
        """The entity kinds this registry holds (e.g. "generator", "plant_set"): what get_entities() takes."""
        return sorted(self._entities["entity_kind"].dropna().unique())

    def list_relation_kinds(self) -> list[str]:
        """The relation kinds this registry holds (e.g. "plant_set_member", "owner"): what
        get_relations() takes."""
        return sorted(self.relation_table["relation_kind"].dropna().unique())

    def list_identifier_kinds(self) -> list[str]:
        """The kinds of code this registry holds (e.g. "ons_id", "ceg_core"): the code columns of get_entities()."""
        return sorted(self.identifier_table["identifier_kind"].dropna().unique())

    def get_entities(self, entity_kind: str | None = None) -> pd.DataFrame:
        """
        The entities of one kind (e.g. "generator"), or all of them, one row each, sorted by
        `entity_id`: `entity_id`, `entity_kind`, `name` and one column per kind of code they go by
        now (e.g. `ons_id`, `ceg_core`; NaN where an entity has none).
        """
        entities = self._entities
        if entity_kind is not None:
            entities = entities[entities["entity_kind"] == _known(entity_kind, self.list_entity_kinds(), "entity")]
        identifiers = self.identifier_table
        preferred = identifiers[identifiers["is_preferred"] & identifiers["entity_id"].isin(entities["entity_id"])]
        # One code column per kind: should the source ever mark two codes of a kind preferred, keep the first.
        codes = preferred.drop_duplicates(["entity_id", "identifier_kind"]).pivot(
            index="entity_id", columns="identifier_kind", values="identifier"
        )
        codes.columns.name = None
        return entities.merge(codes, left_on="entity_id", right_index=True, how="left").sort_values(
            "entity_id", ignore_index=True
        )

    def get_relations(self, entity_id, relation_kind: str | None = None) -> pd.DataFrame:
        """
        The relations of one entity or several (an id, a list or a Series of ids), of one kind
        (e.g. "plant_set_member") or all of them, seen from the entity.

        Returns a DataFrame with `entity_id`, `relation_kind`, `role` ("child" where the entity is
        the relation's child, as a generator in its plant set; "parent" where it is the parent, as
        a generator over its units), `related_id`, `related_entity_kind`, `related_name` and
        `is_current`.
        """
        ids = _ids(entity_id)
        relations = self.relation_table
        if relation_kind is not None:
            relations = relations[
                relations["relation_kind"] == _known(relation_kind, self.list_relation_kinds(), "relation")
            ]
        as_child = relations[relations["child_id"].isin(ids)].rename(
            columns={"child_id": "entity_id", "parent_id": "related_id"}
        )
        as_parent = relations[relations["parent_id"].isin(ids)].rename(
            columns={"parent_id": "entity_id", "child_id": "related_id"}
        )
        related = self._entities.rename(
            columns={"entity_id": "related_id", "entity_kind": "related_entity_kind", "name": "related_name"}
        )
        found = pd.concat([as_child.assign(role="child"), as_parent.assign(role="parent")], ignore_index=True)
        found = found.merge(related, on="related_id", how="left")
        columns = [
            "entity_id",
            "relation_kind",
            "role",
            "related_id",
            "related_entity_kind",
            "related_name",
            "is_current",
        ]
        return found[columns].sort_values(["entity_id", "relation_kind", "related_id"], ignore_index=True)

    def fetch_names(self, entity_id) -> pd.DataFrame:
        """
        Every name one entity or several (an id, a list or a Series of ids) has been published
        under, queried from the API: `entity_id`, `entity_kind`, `name` and `is_preferred` (the
        name it goes by now, listed first). The registry keeps no dates, so older names are in no
        particular order.
        """
        columns = ["entity_id", "entity_kind", "name", "is_preferred"]
        ids = _ids(entity_id).drop_duplicates()
        if ids.empty:
            return pd.DataFrame(columns=columns)
        names = Client().fetch_dataframe(
            f"psr_{self._source}_label",
            data_columns=["entity_id", "value", "is_preferred"],
            # The server's 'in' takes at most 1000 values: past that, read every name (one query) and filter here.
            filters={"entity_id": ids.tolist()} if len(ids) <= 1000 else None,
        )
        names.columns = [column.split(".")[-1] for column in names.columns]
        names = names[names["entity_id"].isin(ids)]
        names = names.rename(columns={"value": "name"}).merge(
            self._entities[["entity_id", "entity_kind"]], on="entity_id"
        )
        return names[columns].sort_values(["entity_id", "is_preferred"], ascending=[True, False], ignore_index=True)

    def __repr__(self) -> str:
        counts = self._entities["entity_kind"].value_counts().sort_index()
        entities = ", ".join(f"{kind}: {count}" for kind, count in counts.items())
        return f"Registry({len(self._entities)} entities ({entities}); {len(self.relation_table)} relations)"


def _ids(entity_id) -> pd.Series:
    """Entity ids as integers, the type the registry holds them in: "1234" finds entity 1234, "abc" finds none."""
    return pd.to_numeric(pd.Series(entity_id, dtype=object), errors="coerce").dropna().astype("int64")


def _known(kind: str, known: list[str], what: str) -> str:
    """The kind in lower case, or an error listing the ones the registry holds."""
    kind = str(kind)
    if kind.lower() not in known:
        raise LakehouseError(
            f"No {what} kind {kind!r} in this registry. list_{what}_kinds() gives the ones it holds: {', '.join(known)}."
        )
    return kind.lower()


def _preferred_join(model: str, entity_id_column: str) -> dict:
    """Outer join a registry table's preferred row for each entity: its current name or code."""
    return {
        "join_model": model,
        "is_outer_join": True,
        "join_filters": [
            {"column": entity_id_column, "value": f"{model}.entity_id", "operator": "="},
            {"column": f"{model}.is_preferred", "value": "true", "operator": "="},
        ],
    }


client = Client()
