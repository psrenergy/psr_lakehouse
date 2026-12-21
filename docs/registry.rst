Registries
==========

A PSR registry maps one data source as a graph. The nodes are
its entities, such as generators, plant sets, substations and companies, and the edges are the
relations between them. It also keeps every code and name each entity has gone by. You can use it
to see how entities connect, translate between a source's codes, and trace how those connections
have changed.

Each registry is spread over four tables: ``psr_<source>_entity``, ``_identifier``, ``_label``
and ``_relation``. ``fetch_registry()`` loads it whole, in two queries, so everything after is local, except old names, which ``fetch_names()`` queries.

The ONS registry
----------------

Each box is an entity kind and each arrow a relation kind, drawn from the relation's parent to its
child: a company owns a generator, a plant set holds it, a generator has units. It is drawn around a
generator, so a company or a substation appears once for each relation it has.

.. mermaid::
   :align: center

   flowchart LR
       C1[company] -->|owner| G[generator]
       C1 -->|operator| G
       PS[plant_set] -->|plant_set_member| G
       C2[company] -->|operator| PS
       S1[substation] -->|substation_plant_set| PS
       SPG[small_plant_group] -->|small_plant_group_member| G
       ER[equivalent_reservoir] -->|equivalent_reservoir_member| R[reservoir]
       R -->|reservoir_generator| G
       C3[company] -->|owner| S2[substation]
       S2 -->|substation_generator| G
       S2 -->|line_from, line_to| TL[transmission_line]
       C4[company] -->|owner| TL
       G -->|generator_generator_unit| GU[generator_unit]

       classDef company fill:#e5e7eb,stroke:#6b7280,color:#111
       classDef group fill:#fde68a,stroke:#b45309,color:#111
       classDef water fill:#a5f3fc,stroke:#0e7490,color:#111
       classDef substation fill:#bfdbfe,stroke:#1d4ed8,color:#111
       classDef line fill:#f3f4f6,stroke:#9ca3af,color:#111
       classDef generator fill:#86efac,stroke:#15803d,color:#111,font-weight:bold
       classDef unit fill:#d9f99d,stroke:#65a30d,color:#111
       class C1,C2,C3,C4 company
       class PS,SPG group
       class ER,R water
       class S1,S2 substation
       class TL line
       class G generator
       class GU unit

A transmission line has two relations to substations, one for each end: ``line_from`` and
``line_to``.

The codes each entity kind goes by, the code columns of ``get_entities()``:

========================  ===================================================
Entity kind               Codes
========================  ===================================================
``generator``             ``ceg_core``, ``ons_id``, ``planning_code_thermal``
``generator_unit``        ``equipment_code``
``plant_set``             ``ons_id``
``small_plant_group``     ``ons_id``
``reservoir``             ``ons_id``, ``planning_code_hydro``
``substation``            ``substation_id``, ``station_id``, ``bus``
``transmission_line``     ``equipment_code``
``company``               none: found by name
``equivalent_reservoir``  none: found by name
========================  ===================================================

The registry itself is the reference: ``list_entity_kinds()``, ``list_relation_kinds()`` and
``list_identifier_kinds()`` give what it holds today.

Loading a registry
------------------

list_registries()
~~~~~~~~~~~~~~~~~

List the registries ``fetch_registry()`` can load: one per ``psr_<source>_entity`` table your
plan includes.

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

``source`` is the registry, e.g. ``"ons"``; ``list_registries()`` lists them, and a source not
among them raises with that list.

``current_relations_only=False`` also loads the relations the source no longer publishes (a
generator keeps a relation to every set it has been in). Codes are always loaded in full, old
ones too; names only as they are now.

The Registry
------------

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

Examples
--------

.. code-block:: python

   from psr.lakehouse import client

   reg = client.fetch_registry("ons")

Find an entity by a code
~~~~~~~~~~~~~~~~~~~~~~~~

``identifier_table`` holds old codes too, and one code can belong to several entities, here a
generator and a substation:

.. code-block:: python

   ids = reg.identifier_table
   ids[ids.identifier == "PRIT60"]

Translate between codes
~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   generators = reg.get_entities("generator")
   generators.loc[generators.ons_id == "RNSDO3", "ceg_core"]

Follow the graph
~~~~~~~~~~~~~~~~

One call per hop: each generator's plant set, then the substation each set connects to.

.. code-block:: python

   sets = reg.get_relations(generators.entity_id, "plant_set_member")
   substations = reg.get_relations(sets.related_id.unique(), "substation_plant_set")

The two ends of transmission lines, and who owns the substations:

.. code-block:: python

   lines = reg.get_entities("transmission_line")
   ends = reg.get_relations(lines.entity_id)
   ends = ends[ends.relation_kind.isin(["line_from", "line_to"])]

   owners = reg.get_relations(reg.get_entities("substation").entity_id, "owner")
   owners.related_name.value_counts()

Old names and relations
~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   reg.fetch_names(1234)   # every name entity 1234 has had, current first

   history = client.fetch_registry("ons", current_relations_only=False)
   history.relation_table.query("not is_current")   # relations the ONS no longer publishes

Plot an entity's surroundings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The registry loads into `networkx <https://networkx.org>`_, which finds paths and neighbourhoods
and draws them with matplotlib (neither is a dependency of this package). Here, the Xingó hydro
plant: its units, labelled by their codes, its substation, and the substations its lines reach.

.. code-block:: python

   import matplotlib.pyplot as plt
   import networkx as nx

   entities = reg.get_entities().set_index("entity_id")

   # Plants, their units and substations, and the lines between substations. Not owners or
   # plant sets: through them, a plant reaches every generator of its company or set.
   kinds = ["generator_generator_unit", "substation_generator", "line_from", "line_to"]
   relations = reg.relation_table[reg.relation_table.relation_kind.isin(kinds)]
   graph = nx.from_pandas_edgelist(relations, "parent_id", "child_id")

   xingo = entities.query("entity_kind == 'generator' and name == 'XINGO'").index[0]
   # Three hops: its units and substation, that substation's lines, the substations at their other end.
   around = entities.loc[list(nx.ego_graph(graph, xingo, radius=3))]

   colors = {"generator": "tab:green", "generator_unit": "yellowgreen", "substation": "tab:blue", "transmission_line": "lightgray"}
   units = around.entity_kind == "generator_unit"
   lines = around.entity_kind == "transmission_line"
   labels = around.equipment_code.where(units, around.name)[~lines]

   subgraph = graph.subgraph(around.index)
   fig, ax = plt.subplots(figsize=(10, 7))
   nx.draw_networkx(
       subgraph,
       nx.spring_layout(subgraph, seed=7),
       ax=ax,
       nodelist=list(around.index),
       node_color=around.entity_kind.map(colors).tolist(),
       node_size=lines.map({True: 60, False: 500}).tolist(),
       labels=labels.to_dict(),
       font_size=8,
   )
   ax.legend(handles=[plt.Line2D([], [], marker="o", ls="", color=c, label=k) for k, c in colors.items()], loc="lower left")
   ax.set_title("Xingó: its units, its substation and the substations its lines reach")
   ax.margins(0.1)
   ax.axis("off")
   plt.show()

.. image:: _static/img/registry_xingo.png
   :alt: Xingó, its six units, the USINA XINGO substation and the five substations its lines reach

Linking to other ONS datasets
-----------------------------

The registry's codes are the keys ONS's own datasets use, so it translates between them and tells
you which rows of one dataset go with which of another:

======================  =========================  ==================================================
Entity kind             Code                       Dataset and column
======================  =========================  ==================================================
``generator``           ``ons_id``                 ``ons_power_plant_hourly_generation.ons_id``, and
                                                   the ``ons_id`` of other plant datasets
``substation``          ``substation_id``          ``ons_substation.substation_id``, with its
                                                   coordinates
``transmission_line``   ``equipment_code``         ``ons_transmission_line.equipment_code``, with its
                                                   length and capacity
``reservoir``           ``planning_code_hydro``    ``ons_reservoir_data.planning_code``, with its
                                                   coordinates (a number there, text here)
======================  =========================  ==================================================

A plant's generation, by its ``ons_id``:

.. code-block:: python

   plant = reg.get_entities("generator").query("name == 'XINGO'")
   generation = client.fetch_dataframe(
       "ons_power_plant_hourly_generation",
       data_columns=["reference_date", "generation"],
       filters={"ons_id": plant.ons_id.iloc[0]},
       start_reference_date="2026-12-01",
       end_reference_date="2026-12-07",
   )

Map a plant's connections
~~~~~~~~~~~~~~~~~~~~~~~~~

The registry says which substations Xingó's lines reach, and which reservoirs share its equivalent
reservoir, NORDESTE; ``ons_substation`` and ``ons_reservoir_data`` say where they are, and
``ons_transmission_line`` how long each line is. Drawn with `plotly <https://plotly.com/python/>`_
(not a dependency of this package) on an OpenStreetMap background, each line straight from one end
to the other. The plant itself has no coordinates; its substation, ``USINA XINGO``, stands beside it,
inside the ring of its reservoir. Hover over a reservoir for its name and river.

.. code-block:: python

   import plotly.graph_objects as go

   xingo = reg.get_entities("generator").query("name == 'XINGO'")
   substation = reg.get_relations(xingo.entity_id, "substation_generator").related_id
   lines = reg.get_relations(substation).query("related_entity_kind == 'transmission_line'").related_id
   ends = reg.get_relations(lines).query("relation_kind in ['line_from', 'line_to']")

   # The registry's codes are the keys of ONS's datasets: substation_id for coordinates...
   codes = reg.get_entities("substation").set_index("entity_id").substation_id
   ends["substation_id"] = ends.related_id.map(codes)
   places = client.fetch_dataframe(
       "ons_substation",
       data_columns=["substation_id", "latitude", "longitude"],
       filters={"substation_id": ends.substation_id.unique().tolist()},
   )
   places.columns = [column.split(".")[-1] for column in places.columns]
   ends = ends.merge(places, on="substation_id")

   # ...and equipment_code for each line's length.
   line_codes = reg.get_entities("transmission_line").set_index("entity_id").equipment_code
   details = client.fetch_dataframe(
       "ons_transmission_line",
       data_columns=["equipment_code", "transmission_line_name", "length_km"],
       filters={"equipment_code": line_codes[lines].tolist()},
   )
   details.columns = [column.split(".")[-1] for column in details.columns]
   ends = ends.merge(details, left_on=ends.entity_id.map(line_codes), right_on="equipment_code")

   # ...and planning_code_hydro for where the reservoirs of Xingó's equivalent reservoir are.
   reservoir = reg.get_relations(xingo.entity_id, "reservoir_generator").related_id
   equivalent = reg.get_relations(reservoir, "equivalent_reservoir_member")
   members = reg.get_relations(equivalent.related_id, "equivalent_reservoir_member").related_id
   planning_codes = reg.get_entities("reservoir").set_index("entity_id").planning_code_hydro
   reservoirs = client.fetch_dataframe(
       "ons_reservoir_data",
       data_columns=["reservoir_name", "river_name", "latitude", "longitude"],
       filters={"planning_code": planning_codes[members].dropna().astype(int).tolist()},
   )
   reservoirs.columns = [column.split(".")[-1] for column in reservoirs.columns]

   fig = go.Figure()
   for _, line in ends.groupby("entity_id"):
       fig.add_trace(go.Scattermap(
           lat=line.latitude, lon=line.longitude, mode="lines", line_width=3,
           name=f"{' '.join(line.transmission_line_name.iloc[0].split())} - {line.length_km.iloc[0]:.0f} km",
       ))
   fig.add_trace(go.Scattermap(
       lat=reservoirs.latitude, lon=reservoirs.longitude, mode="markers",
       name=f"Reservoirs of {equivalent.related_name.iloc[0]}", marker_size=18, marker_color="royalblue",
       hovertext=reservoirs.reservoir_name + " (" + reservoirs.river_name + ")", hoverinfo="text",
   ))
   stations = ends.drop_duplicates("related_id")
   fig.add_trace(go.Scattermap(
       lat=stations.latitude, lon=stations.longitude, mode="markers+text", name="Substations",
       text=stations.related_name, textposition="top right", marker_size=12, marker_color="black",
   ))
   fig.update_layout(
       map_style="carto-positron",
       map_center={"lat": stations.latitude.mean(), "lon": stations.longitude.mean()},
       map_zoom=6,
       # No zooming or panning out of the region, 4 degrees around the substations and reservoirs.
       map_bounds={
           "west": min(stations.longitude.min(), reservoirs.longitude.min()) - 4,
           "east": max(stations.longitude.max(), reservoirs.longitude.max()) + 4,
           "south": min(stations.latitude.min(), reservoirs.latitude.min()) - 4,
           "north": max(stations.latitude.max(), reservoirs.latitude.max()) + 4,
       },
       # Under the map, where it hides nothing.
       legend={"orientation": "h", "y": 0, "yanchor": "top"},
       margin={"l": 0, "r": 0, "t": 0, "b": 0},
   )
   fig.show()

.. raw:: html

   <iframe src="_static/registry_xingo_map.html"
           title="Map of Xingó, the substations its lines reach and the reservoirs of NORDESTE"
           width="100%" height="750" style="border: none"></iframe>

Without loading the registry
----------------------------

For a one-off lookup, query a table directly:

.. code-block:: python

   client.fetch_dataframe("psr_ons_identifier", filters={"value": "PRIT60"})
