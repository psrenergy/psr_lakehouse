API Reference
=============

This page provides detailed documentation of the PSR Lakehouse Client API.

Client Class
------------

The main interface for interacting with the PSR Lakehouse API. The client uses a singleton pattern to ensure only one instance exists throughout your application.

.. code-block:: python

   from psr.lakehouse import client

Initialization
~~~~~~~~~~~~~~

The client is automatically initialized as a singleton. You can configure it using:

.. code-block:: python

   from psr.lakehouse import initialize

   initialize(
       base_url="https://api.example.com",
       pat="psr_...",
   )

Or set environment variables before importing:

.. code-block:: bash

   LAKEHOUSE_API_URL="https://api.example.com"
   LAKEHOUSE_PAT="psr_..."

Generate a token at https://cockpit.psr-inc.com. A rejected or unentitled token
raises ``LakehouseAuthError`` during initialization, and so does a missing one.

whoami()
~~~~~~~~

.. code-block:: python

   from psr.lakehouse import whoami

   whoami()

Returns the account the configured token belongs to and its active plan.

usage()
~~~~~~~

.. code-block:: python

   from psr.lakehouse import usage

   usage()

Prints the account, its plan, the tables it can query and how much of the plan's
limits are used (the weekly row quota). Unlike ``whoami()``, it
asks the API again, so the rows-used figure is current. Returns ``None``.

**Raises:**

* ``LakehouseAuthError`` - If no personal access token is configured

Data Fetching Methods
----------------------

fetch_dataframe()
~~~~~~~~~~~~~~~~~

Fetch data from the API and return as a pandas DataFrame using a simplified interface.

**Signature:**

.. code-block:: python

   def fetch_dataframe(
       table_name: str,
       data_columns: list[str] | None = None,
       filters: dict | None = None,
       start_reference_date: str | None = None,
       end_reference_date: str | None = None,
       group_by: list[str] | None = None,
       aggregation_method: str | None = None,
       datetime_granularity: str | None = None,
       order_by: list[dict] | None = None,
       joins: list[dict] | None = None,
       latest_only: bool = True,
       output_timezone: str = "America/Sao_Paulo",
       page_size: int = 10000,
       timeout: int = 600,
   ) -> pd.DataFrame

**Parameters:**

* ``table_name`` (str) - Name of the table to query in snake_case format (e.g., ``"ccee_spot_price"``)
* ``data_columns`` (list[str], optional) - Columns to fetch. If not provided, all columns will be fetched.
* ``filters`` (dict, optional) - Dictionary of column-value pairs for equality filtering (e.g., ``{"subsystem": "SOUTHEAST"}``)
* ``start_reference_date`` (str, optional) - Start date filter in ISO format (inclusive), e.g., ``"2023-05-01"``
* ``end_reference_date`` (str, optional) - End date filter in ISO format (inclusive), e.g., ``"2023-05-02"``
* ``group_by`` (list[str], optional) - List of columns to group by for aggregation
* ``aggregation_method`` (str, optional) - Aggregation method when using ``group_by``. Options: ``"sum"``, ``"avg"``, ``"min"``, ``"max"``
* ``datetime_granularity`` (str, optional) - Temporal aggregation level. Options: ``"hour"``, ``"day"``, ``"month"``, ``"year"``
* ``order_by`` (list[dict], optional) - Sort order as list of dictionaries with ``column`` and ``direction`` (``"asc"`` or ``"desc"``)
* ``output_timezone`` (str, optional) - Output timezone for datetime fields. Default: ``"America/Sao_Paulo"``

**Returns:**

* ``pd.DataFrame`` - Query results as a pandas DataFrame. If the weekly row
  quota runs out partway through, the first rows that fit are returned and a
  notice is printed to stderr; see ``usage()``.

**Raises:**

* ``LakehouseError`` - If ``group_by`` and ``aggregation_method`` are not provided together, or if an unsupported aggregation method is specified

**Example:**

.. code-block:: python

   # Basic fetch
   df = client.fetch_dataframe(
       table_name="ccee_spot_price",
       data_columns=["reference_date", "subsystem", "spot_price"],
       start_reference_date="2023-05-01",
       end_reference_date="2023-05-02",
   )

   # With filtering
   df = client.fetch_dataframe(
       table_name="ons_stored_energy_subsystem",
       data_columns=["reference_date", "verified_stored_energy_percentage"],
       start_reference_date="2023-05-01",
       end_reference_date="2023-05-02",
       filters={"subsystem": "SOUTHEAST"},
   )

   # With aggregation
   df = client.fetch_dataframe(
       table_name="ccee_spot_price",
       data_columns=["spot_price"],
       start_reference_date="2023-01-01",
       end_reference_date="2023-02-01",
       group_by=["subsystem"],
       aggregation_method="avg",
   )

   # With temporal aggregation
   df = client.fetch_dataframe(
       table_name="ons_power_plant_hourly_generation",
       data_columns=["plant_type", "generation"],
       start_reference_date="2025-01-01",
       end_reference_date="2025-01-31",
       group_by=["reference_date", "plant_type"],
       aggregation_method="sum",
       datetime_granularity="day",
   )

   # With ordering
   df = client.fetch_dataframe(
       table_name="ccee_spot_price",
       data_columns=["spot_price"],
       start_reference_date="2023-01-01",
       end_reference_date="2023-02-01",
       order_by=[
           {"column": "reference_date", "direction": "desc"},
           {"column": "subsystem", "direction": "asc"},
       ],
   )

fetch_dataframe_from_query()
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Fetch data using a custom JSON query body. This method provides access to advanced features like joins, custom operators, and complex ordering.

**Signature:**

.. code-block:: python

   def fetch_dataframe_from_query(
       json_body: dict,
       page_size: int = 10000,
       timeout: int = 600,
   ) -> pd.DataFrame

**Parameters:**

* ``json_body`` (dict) - JSON request body for the query. See Query Structure below.
* ``page_size`` (int, optional) - Number of results per page. Default: 10000

**Returns:**

* ``pd.DataFrame`` - Query results as a pandas DataFrame. Truncated to the rows that fit
  if the weekly row quota runs out, as with ``fetch_dataframe()``.

**Query Body Structure:**

The ``json_body`` parameter accepts a dictionary with the following structure:

.. code-block:: python

   {
       "query_data": [
           "ModelName.column1",
           "ModelName.column2"
       ],
       "query_filters": [
           {
               "column": "ModelName.column_name",
               "operator": ">=",  # Operators: =, !=, >, <, >=, <=
               "value": "value"
           }
       ],
       "group_by": {
           "group_by_clause": ["ModelName.column1"],
           "default_aggregation_method": "sum",  # Options: sum, avg, min, max
           "datetime_granularity": "day"  # Options: hour, day, month, year
       },
       "order_by": [
           {
               "column": "ModelName.column_name",
               "direction": "asc"  # or "desc"
           }
       ],
       "joins": [
           {
               "join_model": "OtherModelName",
               "join_filters": [
                   {
                       "column": "ModelName.key_column",
                       "value": "OtherModelName.key_column",
                       "operator": "="
                   }
               ],
               "is_outer_join": False  # or True
           }
       ],
       "output_timezone": "America/Sao_Paulo"
   }

**Notes:**

* Model names use PascalCase (e.g., ``ONSPowerPlantHourlyGeneration``)
* All fields except ``query_data`` are optional
* The method automatically handles pagination and fetches all pages

**Example:**

.. code-block:: python

   df = client.fetch_dataframe_from_query({
       "query_data": [
           "ONSPowerPlantHourlyGeneration.reference_date",
           "ONSPowerPlantHourlyGeneration.plant_type",
           "ONSPowerPlantHourlyGeneration.generation"
       ],
       "group_by": {
           "group_by_clause": [
               "ONSPowerPlantHourlyGeneration.reference_date",
               "ONSPowerPlantHourlyGeneration.plant_type"
           ],
           "default_aggregation_method": "sum",
           "datetime_granularity": "day"
       },
       "query_filters": [
           {
               "column": "ONSPowerPlantHourlyGeneration.reference_date",
               "operator": ">=",
               "value": "2025-01-01"
           }
       ]
   })

Registries
----------

A PSR registry maps one data source (ONS today, ANEEL and CCEE later) as a graph. The nodes are
its entities, such as generators, plant sets, substations and companies, and the edges are the
relations between them. It also keeps every code and name each entity has gone by. You can use it
to see how entities connect, translate between a source's codes, and trace how those connections
have changed.

Each registry is spread over four tables: ``psr_<source>_entity``, ``_identifier``, ``_label``
and ``_relation``. ``fetch_registry()`` loads it whole, in two queries (about 46k rows for
the ONS), so everything after is local, except old names, which ``fetch_names()`` queries.

list_registries()
~~~~~~~~~~~~~~~~~

List the registries ``fetch_registry()`` can load: one per ``psr_<source>_entity`` table.

.. code-block:: python

   def list_registries() -> list[str]

.. code-block:: python

   client.list_registries()   # ["ons"]

fetch_registry()
~~~~~~~~~~~~~~~~

.. code-block:: python

   def fetch_registry(
       source: str, current_relations_only: bool = True, page_size: int = 10000, timeout: int = 600
   ) -> Registry

``source`` is the registry, e.g. ``"ons"``; ``list_registries()`` lists them.

``current_relations_only=False`` also loads the relations the source no longer publishes (a
generator keeps a relation to every set it has been in). Codes are always loaded in full, old
ones too; names only as they are now. The returned ``Registry`` has:

* ``list_entity_kinds()``, ``list_relation_kinds()``, ``list_identifier_kinds()`` - the values
  the methods below take. An unknown kind raises with the list.
* ``get_entities(entity_kind=None)`` - one row per entity of a kind (or all): ``entity_id``,
  ``entity_kind``, ``name``, and one column per kind of code it goes by now (e.g. ``ons_id``,
  ``ceg_core``)
* ``get_relations(entity_id, relation_kind=None)`` - the relations of an id, a list or a Series of
  ids, seen from the entity: ``entity_id``, ``relation_kind``, ``role`` (``"child"`` where the
  entity is the relation's child, as a generator in its plant set; ``"parent"`` where it is the
  parent, as a generator over its units), ``related_id``, ``related_entity_kind``,
  ``related_name`` and ``is_current``
* ``identifier_table`` - one row per code any entity has carried, old ones too: ``entity_id``,
  ``entity_kind``, ``name``, ``identifier_kind``, ``identifier`` and ``is_preferred``
* ``fetch_names(entity_id)`` - every name an id, a list or a Series of ids has been published
  under, queried from the API: ``entity_id``, ``entity_kind``, ``name`` and ``is_preferred``
  (current name first). The registry keeps no dates, so older names are in no particular order
* ``relation_table`` - one row per relation: ``relation_kind``, ``parent_id``, ``child_id``,
  ``is_current``

.. code-block:: python

   reg = client.fetch_registry("ons")
   reg.list_entity_kinds()

   generators = reg.get_entities("generator")
   reg.get_relations(1234)                             # one entity's relations, the other end named
   reg.fetch_names(1234)                               # every name it has had, current first

   # A chain, one call per hop: each generator's plant set, then that set's substation
   sets = reg.get_relations(generators.entity_id, "plant_set_member")
   substations = reg.get_relations(sets.related_id, "substation_plant_set")

For a one-off lookup without loading the registry, query a table directly, e.g.
``client.fetch_dataframe("psr_ons_identifier", filters={"value": "PRIT60"})``.

Change Tracking
---------------

last_updated()
~~~~~~~~~~~~~~

List each day of a table that holds data, with the last time any of its rows was
written. Use it to fetch again only the days that changed since you fetched them.

**Signature:**

.. code-block:: python

   def last_updated(
       table_name: str,
       since: str | date,
       until: str | date,
   ) -> pd.DataFrame

**Parameters:**

* ``table_name`` (str) - Table name in snake_case or PascalCase (e.g., ``"ons_power_plant_hourly_generation"``)
* ``since`` (str | date) - First day to look at (inclusive), e.g., ``"2025-10-01"``
* ``until`` (str | date) - Last day to look at (inclusive), e.g., ``"2025-10-31"``

**Returns:**

* ``pd.DataFrame`` - One row per day holding data, sorted by date. Days without data are left out.

  * ``date`` - When the day starts in the table's time zone: its midnight, or 01:00 where the
    clocks skip midnight. Naive for a table of plain dates
  * ``last_updated_at`` - The last time any row of the day was written or deleted, in UTC

  ``attrs["column"]`` names the column the days are of (not always ``reference_date``),
  and ``attrs["timezone"]`` the zone they are cut in (``None`` for a table of plain dates).

**Notes:**

* Call this before fetching the days, not after: a write landing in between
  would show here but not in your data, and would never be fetched again.
* Fetch a day again on ``attrs["column"]`` and in ``attrs["timezone"]``, passed as
  ``output_timezone``: in another zone its edges move by hours. ``fetch_dataframe()``
  filters ``reference_date``; for a table tracked on another column, filter that
  one with ``fetch_dataframe_from_query()``.
* Keep ``last_updated_at`` for each day you fetched, and fetch a day again when
  it changes: it has a revised value, a new datapoint or a deleted one since.
  Compare with this value, not with when you fetched: rows are stamped before
  they are committed.
* The API answers at most 90 days per call; longer ranges are requested in
  90-day pieces.
* Each day returned counts as one row towards the weekly row quota. Unlike
  ``fetch_dataframe()``, if the quota runs out partway through a long range this
  raises instead of returning part of it: a day left out would look unchanged.

**Raises:**

* ``LakehouseError`` - If ``since`` is after ``until``, if the table does not exist
  or is not in your plan, if the weekly row quota runs out, or if the table has no
  days to track: it has no date in its key, or each publication replaces it whole
  (the error names the column to watch instead)

**Example:**

.. code-block:: python

   days = client.last_updated(
       "ons_power_plant_hourly_generation",
       since="2025-10-01",
       until="2025-10-31",
   )

.. code-block:: text

                          date           last_updated_at
   0 2025-10-01 00:00:00-03:00 2025-12-19 03:00:00+00:00
   1 2025-10-02 00:00:00-03:00 2025-12-19 03:00:00+00:00
   ...

Schema Discovery Methods
-------------------------

list_tables()
~~~~~~~~~~~~~

List all available table names in the API.

**Signature:**

.. code-block:: python

   def list_tables() -> list[str]

**Returns:**

* ``list[str]`` - Sorted list of table names in PascalCase (e.g., ``["CCEESpotPrice", "ONSEnergyLoadDaily", ...]``)

**Example:**

.. code-block:: python

   tables = client.list_tables()
   print(f"Available tables: {len(tables)}")
   for table in tables[:10]:
       print(f"  - {table}")

get_schema()
~~~~~~~~~~~~

Get detailed schema information for a specific table.

**Signature:**

.. code-block:: python

   def get_schema(table_name: str) -> dict

**Parameters:**

* ``table_name`` (str) - Table name in snake_case or PascalCase (e.g., ``"ccee_spot_price"`` or ``"CCEESpotPrice"``)

**Returns:**

* ``dict`` - Dictionary mapping field names to their metadata. Each field contains:
  
  * ``type`` (str) - Field type: ``string``, ``integer``, ``number``, ``enum``, ``boolean``, etc.
  * ``nullable`` (bool) - Whether the field can be null
  * ``title`` (str, optional) - Human-readable field name
  * ``description`` (str, optional) - Field description
  * ``format`` (str, optional) - Format specification (e.g., ``date-time``)
  * ``enum_values`` (list[str], optional) - Allowed values for enum fields

**Example:**

.. code-block:: python

   schema = client.get_schema("ccee_spot_price")
   
   for field_name, field_info in schema.items():
       print(f"\n{field_name}:")
       print(f"  Type: {field_info['type']}")
       print(f"  Nullable: {field_info['nullable']}")
       
       if 'description' in field_info:
           print(f"  Description: {field_info['description']}")
       
       if 'enum_values' in field_info:
           print(f"  Allowed values: {field_info['enum_values']}")

**Example Output:**

.. code-block:: python

   {
       'id': {
           'type': 'integer',
           'nullable': True,
           'title': 'Id'
       },
       'reference_date': {
           'type': 'string',
           'nullable': False,
           'format': 'date-time',
           'title': 'Reference Date',
           'description': 'Timestamp of the spot price'
       },
       'subsystem': {
           'type': 'enum',
           'nullable': True,
           'description': 'Subsystem identifier',
           'enum_values': [
               'NORTH',
               'NORTHEAST',
               'SOUTHEAST',
               'SOUTH'
           ]
       },
       'spot_price': {
           'type': 'number',
           'nullable': False,
           'title': 'Spot Price',
           'description': 'Spot price in R$/MWh'
       }
   }

get_table_columns()
~~~~~~~~~~~~~~~~~~~

Get a list of column names for a given table.

**Signature:**

.. code-block:: python

   def get_table_columns(table_name: str) -> list[str]

**Parameters:**

* ``table_name`` (str) - Table name in snake_case or PascalCase

**Returns:**

* ``list[str]`` - List of column names

**Example:**

.. code-block:: python

   columns = client.get_table_columns("ccee_spot_price")
   print(f"Columns: {columns}")
   # Output: ['id', 'reference_date', 'subsystem', 'spot_price', 'updated_at', ...]

Exceptions
----------

LakehouseError
~~~~~~~~~~~~~~

Base exception class for all PSR Lakehouse errors.

**Common Scenarios:**

* Invalid aggregation method specified
* Missing required parameters (e.g., ``group_by`` without ``aggregation_method``)
* API connection errors
* Authentication failures
* A query the server cancelled for running too long (``HTTP 504``). It is not
  retried: the message says how to narrow the query

**Example:**

.. code-block:: python

   from psr.lakehouse.exceptions import LakehouseError
   
   try:
       df = client.fetch_dataframe(
           table_name="ccee_spot_price",
           group_by=["subsystem"],
           # Missing aggregation_method - will raise LakehouseError
       )
   except LakehouseError as e:
       print(f"Error: {e}")

Best Practices
--------------

1. **Use Appropriate Method**
   
   * Use ``fetch_dataframe()`` for simple queries
   * Use ``fetch_dataframe_from_query()`` for complex queries with joins or advanced filtering

2. **Schema Discovery**
   
   * Always explore schema with ``get_schema()`` before querying unfamiliar tables
   * Use ``list_tables()`` to discover available data sources

3. **Date Filtering**
   
   * Always specify date ranges for large tables to avoid fetching excessive data
   * Use ISO format for dates: ``"2023-05-01"``

4. **Pagination**
   
   * The client automatically handles pagination, following the cursor each page carries
   * For very large datasets, consider breaking queries into smaller date ranges

5. **Error Handling**
   
   * Always wrap API calls in try-except blocks
   * Handle ``LakehouseError`` for application-specific errors

6. **Performance**
   
   * Use aggregation at the API level rather than fetching raw data
   * Specify only the columns you need in ``data_columns``
   * Use filters to reduce data transfer

Type Conversion
---------------

The client automatically handles type conversions:

* **Datetime columns**: Columns ending in ``reference_date`` are converted to ``pd.Timestamp`` in ``output_timezone``; plain dates stay naive
* **Numeric types**: Numeric fields are preserved as appropriate pandas dtypes

Connection Management
---------------------

The HTTP connector validates connectivity during initialization by performing a health check against the API. The singleton pattern ensures connection resources are reused throughout your application lifecycle.
