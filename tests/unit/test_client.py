import pandas as pd
import pytest
import responses

import psr.lakehouse
from psr.lakehouse.exceptions import LakehouseError


def make_query_response(data: list, page: int = 1, page_size: int = 1000, has_next: bool = False):
    """Helper to create a standard query API response in the columnar format."""
    columns = list(data[0].keys()) if data else []
    rows = [[record[col] for col in columns] for record in data]

    return {
        "data": {"columns": columns, "rows": rows},
        "pagination": {
            "page": page,
            "page_size": page_size,
            "has_next": has_next,
            "has_prev": page > 1,
        },
        "query_info": {
            "sql": "SELECT ...",
            "columns_selected": len(columns),
            "has_filters": True,
            "has_joins": False,
            "has_group_by": False,
        },
    }


def make_records_response(data: list, page: int = 1, page_size: int = 1000, has_next: bool = False):
    """Helper to create a query API response in the legacy records format."""
    response = make_query_response(data, page=page, page_size=page_size, has_next=has_next)
    response["data"] = data
    return response


class TestFetchDataframe:
    @responses.activate
    def test_fetch_dataframe_basic(self):
        """Test basic data fetching."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "NORTH",
                "CCEESpotPrice.spot_price": 69.04,
            },
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTH",
                "CCEESpotPrice.spot_price": 70.00,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            start_reference_date="2023-05-01",
            end_reference_date="2023-05-02",
        )

        assert len(df) == 2
        assert "CCEESpotPrice.spot_price" in df.columns
        assert "CCEESpotPrice.subsystem" in df.columns

    @responses.activate
    def test_fetch_dataframe_without_columns_requests_all_columns(self):
        """Test that omitting data_columns requests every column of the table explicitly."""

        import json

        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "reference_date": {"type": "string", "format": "date-time"},
                            "subsystem": {"type": "string"},
                            "spot_price": {"type": "number"},
                        },
                    }
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response([]),
            status=200,
        )

        psr.lakehouse.client.fetch_dataframe(table_name="ccee_spot_price")

        request_body = json.loads(responses.calls[-1].request.body)
        assert request_body["query_data"] == [
            "CCEESpotPrice.reference_date",
            "CCEESpotPrice.subsystem",
            "CCEESpotPrice.spot_price",
        ]

    @responses.activate
    def test_fetch_dataframe_with_filters(self):
        """Test data fetching with filters."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTHEAST",
                "CCEESpotPrice.spot_price": 69.04,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            filters={"subsystem": "SOUTHEAST"},
        )

        assert len(df) == 1
        assert "CCEESpotPrice.subsystem" in df.columns
        assert df["CCEESpotPrice.subsystem"].iloc[0] == "SOUTHEAST"

    @responses.activate
    def test_fetch_dataframe_with_list_filter_uses_in_operator(self):
        """Test that a list filter value is sent as an 'in' filter."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "NORTH",
                "CCEESpotPrice.spot_price": 65.0,
            },
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTH",
                "CCEESpotPrice.spot_price": 70.0,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            filters={"subsystem": ["NORTH", "SOUTH"]},
        )

        assert len(df) == 2

        import json

        request_body = json.loads(responses.calls[0].request.body)
        subsystem_filters = [f for f in request_body["query_filters"] if f["column"] == "CCEESpotPrice.subsystem"]
        assert subsystem_filters == [
            {"column": "CCEESpotPrice.subsystem", "value": ["NORTH", "SOUTH"], "operator": "in"}
        ]

    @responses.activate
    def test_fetch_dataframe_latest_only_forwarded(self):
        """Test that latest_only defaults to True and is forwarded in the request body."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.spot_price": 69.04,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        import json

        psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "spot_price"],
        )
        request_body = json.loads(responses.calls[0].request.body)
        assert request_body["latest_only"] is True

        psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "spot_price"],
            latest_only=False,
        )
        request_body = json.loads(responses.calls[1].request.body)
        assert request_body["latest_only"] is False

    @responses.activate
    def test_fetch_dataframe_from_query_applies_defaults(self):
        """Test that a hand-built query body gets the same defaults as the alias methods."""

        import json

        mock_data = [
            {
                "ONSWindCurtailment.id": 1,
                "ONSWindCurtailment.reference_date": "2026-07-01T00:00:00-03:00",
                "ONSWindCurtailment.generation": 458.25,
            },
        ]

        for _ in range(2):
            responses.add(
                responses.POST,
                "https://test-api.example.com/query/",
                json=make_query_response(mock_data),
                status=200,
            )

        psr.lakehouse.client.fetch_dataframe_from_query(
            {"query_data": ["ONSWindCurtailment.reference_date", "ONSWindCurtailment.generation"]}
        )
        request_body = json.loads(responses.calls[0].request.body)
        assert request_body["latest_only"] is True
        assert request_body["output_timezone"] == "America/Sao_Paulo"

        psr.lakehouse.client.fetch_dataframe_from_query(
            {
                "query_data": ["ONSWindCurtailment.reference_date"],
                "latest_only": False,
                "output_timezone": "UTC",
            }
        )
        request_body = json.loads(responses.calls[1].request.body)
        assert request_body["latest_only"] is False
        assert request_body["output_timezone"] == "UTC"

    def test_fetch_dataframe_with_empty_list_filter_raises_error(self):
        """Test that an empty list filter value raises an error."""

        with pytest.raises(LakehouseError, match="empty list"):
            psr.lakehouse.client.fetch_dataframe(
                table_name="ccee_spot_price",
                data_columns=["reference_date", "subsystem", "spot_price"],
                filters={"subsystem": []},
            )

    @responses.activate
    def test_fetch_dataframe_empty_result(self):
        """Test handling of empty results."""

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response([]),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            start_reference_date="2099-01-01",
            end_reference_date="2099-01-02",
        )

        assert df.empty

    @responses.activate
    def test_fetch_dataframe_pagination(self):
        """Test automatic pagination handling."""

        # First page
        page1_data = [
            {
                "ONSEnergyLoadDaily.reference_date": "2023-05-01T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "NORTH",
                "ONSEnergyLoadDaily.value": 1,
            }
        ]
        # Second page
        page2_data = [
            {
                "ONSEnergyLoadDaily.reference_date": "2023-05-01T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTH",
                "ONSEnergyLoadDaily.value": 2,
            }
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(page1_data, page=1, page_size=1, has_next=True),
            status=200,
        )

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(page2_data, page=2, page_size=1),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ons_energy_load_daily",
            data_columns=["reference_date", "subsystem", "value"],
        )

        assert len(df) == 2
        assert len(responses.calls) == 2
        # This server sends no cursor, so the next page is asked for by number.
        assert "page=2" in responses.calls[1].request.url

    @responses.activate
    def test_fetch_dataframe_follows_the_cursor(self):
        """A cursor page costs what page 1 does; asking for page 2 re-reads page 1."""
        page1 = make_query_response([{"ONSEnergyLoadDaily.value": 1}], has_next=True)
        page1["pagination"]["next_cursor"] = "abc"
        responses.add(responses.POST, "https://test-api.example.com/query/", json=page1, status=200)
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response([{"ONSEnergyLoadDaily.value": 2}]),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(table_name="ons_energy_load_daily", data_columns=["value"])

        assert df["ONSEnergyLoadDaily.value"].tolist() == [1, 2]
        second = responses.calls[1].request
        assert "cursor=abc" in second.url and "page=" not in second.url
        assert second.body == responses.calls[0].request.body

    @responses.activate
    def test_reference_dates_across_a_clock_change(self):
        """Offsets differ on either side of a DST change; a plain date has none and stays naive."""
        rows = [
            {"T.reference_date": "2018-02-17T23:00:00-02:00", "T.date_reference_date": "2018-02-17"},
            {"T.reference_date": "2018-02-18T23:00:00-03:00", "T.date_reference_date": "2018-02-18"},
        ]
        responses.add(responses.POST, "https://test-api.example.com/query/", json=make_query_response(rows), status=200)

        df = psr.lakehouse.client.fetch_dataframe_from_query({"query_data": ["T.reference_date"]})

        assert str(df["T.reference_date"].dt.tz) == "America/Sao_Paulo"
        assert df["T.reference_date"].dt.hour.tolist() == [23, 23]
        assert df["T.date_reference_date"].dt.tz is None
        assert df["T.date_reference_date"].dt.day.tolist() == [17, 18]

        # Without a zone the server sends UTC, a truncated bucket with no offset at all.
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response([{"T.reference_date": "2018-02-17T00:00:00"}]),
            status=200,
        )
        df = psr.lakehouse.client.fetch_dataframe_from_query(
            {"query_data": ["T.reference_date"], "output_timezone": None}
        )
        assert df["T.reference_date"].tolist() == [pd.Timestamp("2018-02-17", tz="UTC")]

    @responses.activate
    def test_fetch_dataframe_stops_at_the_page_that_spends_the_quota(self, capsys):
        """The next page would be a 429, so return the rows that arrived and say why."""
        page1_data = [{"ONSEnergyLoadDaily.value": 1}, {"ONSEnergyLoadDaily.value": 2}]
        page1 = make_query_response(page1_data, page=1, page_size=10, has_next=True)
        page1["pagination"]["quota_exhausted"] = True
        responses.add(responses.POST, "https://test-api.example.com/query/", json=page1, status=200)

        df = psr.lakehouse.client.fetch_dataframe(table_name="ons_energy_load_daily", data_columns=["value"])

        assert len(df) == 2
        assert len(responses.calls) == 1
        assert "weekly row quota is used up" in capsys.readouterr().err

    @responses.activate
    def test_fetch_dataframe_page_size_forwarded(self):
        """Test that custom page_size is sent as a query parameter to /query/."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "NORTH",
                "CCEESpotPrice.spot_price": 69.04,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data, page_size=500),
            status=200,
        )

        psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "spot_price"],
            page_size=500,
        )

        assert len(responses.calls) == 1
        request_url = responses.calls[0].request.url
        assert "page_size=500" in request_url
        assert "response_format=columnar" in request_url

    @responses.activate
    def test_fetch_dataframe_records_format_fallback(self):
        """Test that a records-shaped response (server predating columnar) is still handled."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "NORTH",
                "CCEESpotPrice.spot_price": 69.04,
            },
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTH",
                "CCEESpotPrice.spot_price": 70.00,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_records_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
        )

        assert len(df) == 2
        assert "CCEESpotPrice.spot_price" in df.columns
        assert df["CCEESpotPrice.subsystem"].tolist() == ["NORTH", "SOUTH"]

    def test_fetch_dataframe_timeout_forwarded(self):
        """Test that custom timeout is forwarded to connector.post()."""
        from unittest.mock import patch

        mock_response = make_query_response(
            [{"CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00", "CCEESpotPrice.spot_price": 69.04}],
        )

        with patch.object(psr.lakehouse.connector, "post", return_value=mock_response) as mock_post:
            psr.lakehouse.client.fetch_dataframe(
                table_name="ccee_spot_price",
                data_columns=["reference_date", "spot_price"],
                timeout=120,
            )

            mock_post.assert_called_once()
            _, kwargs = mock_post.call_args
            assert kwargs["timeout"] == 120

    @responses.activate
    def test_fetch_dataframe_with_aggregation(self):
        """Test data fetching with group_by and aggregation."""

        mock_data = [
            {"CCEESpotPrice.subsystem": "NORTH", "CCEESpotPrice.spot_price": 65.0},
            {"CCEESpotPrice.subsystem": "SOUTH", "CCEESpotPrice.spot_price": 70.0},
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["spot_price"],
            group_by=["subsystem"],
            aggregation_method="avg",
        )

        assert len(df) == 2

    def test_fetch_dataframe_group_by_without_aggregation_raises_error(self):
        """Test that group_by without aggregation_method raises error."""
        with pytest.raises(LakehouseError, match="Both 'group_by' and 'aggregation_method' must be provided together"):
            psr.lakehouse.client.fetch_dataframe(
                table_name="ccee_spot_price",
                data_columns=["spot_price"],
                group_by=["subsystem"],
            )

    def test_fetch_dataframe_aggregation_without_group_by_raises_error(self):
        """Test that aggregation_method without group_by raises error."""
        with pytest.raises(LakehouseError, match="Both 'group_by' and 'aggregation_method' must be provided together"):
            psr.lakehouse.client.fetch_dataframe(
                table_name="ccee_spot_price",
                data_columns=["spot_price"],
                aggregation_method="avg",
            )

    @responses.activate
    def test_high_level_vs_low_level_basic_query(self):
        """Test that fetch_dataframe produces same result as fetch_dataframe_from_query for basic query."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "NORTH",
                "CCEESpotPrice.spot_price": 69.04,
            },
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTH",
                "CCEESpotPrice.spot_price": 70.00,
            },
        ]

        # Setup mock for both calls
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # High-level query
        df_high = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            start_reference_date="2023-05-01",
            end_reference_date="2023-05-02",
        )

        # Equivalent low-level query
        df_low = psr.lakehouse.client.fetch_dataframe_from_query(
            {
                "query_data": [
                    "CCEESpotPrice.reference_date",
                    "CCEESpotPrice.subsystem",
                    "CCEESpotPrice.spot_price",
                ],
                "query_filters": [
                    {"column": "CCEESpotPrice.reference_date", "operator": ">=", "value": "2023-05-01"},
                    {"column": "CCEESpotPrice.reference_date", "operator": "<=", "value": "2023-05-02"},
                ],
                "output_timezone": "America/Sao_Paulo",
            }
        )

        # Compare results
        assert len(df_high) == len(df_low)
        assert list(df_high.columns) == list(df_low.columns)
        pd.testing.assert_frame_equal(df_high, df_low)

    @responses.activate
    def test_high_level_vs_low_level_with_filters(self):
        """Test that fetch_dataframe with filters produces same result as fetch_dataframe_from_query."""

        mock_data = [
            {
                "CCEESpotPrice.reference_date": "2023-05-01T00:00:00-03:00",
                "CCEESpotPrice.subsystem": "SOUTHEAST",
                "CCEESpotPrice.spot_price": 69.04,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # High-level query with filters
        df_high = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["reference_date", "subsystem", "spot_price"],
            filters={"subsystem": "SOUTHEAST"},
            start_reference_date="2023-05-01",
            end_reference_date="2023-05-02",
        )

        # Equivalent low-level query
        df_low = psr.lakehouse.client.fetch_dataframe_from_query(
            {
                "query_data": [
                    "CCEESpotPrice.reference_date",
                    "CCEESpotPrice.subsystem",
                    "CCEESpotPrice.spot_price",
                ],
                "query_filters": [
                    {"column": "CCEESpotPrice.subsystem", "operator": "=", "value": "SOUTHEAST"},
                    {"column": "CCEESpotPrice.reference_date", "operator": ">=", "value": "2023-05-01"},
                    {"column": "CCEESpotPrice.reference_date", "operator": "<=", "value": "2023-05-02"},
                ],
                "output_timezone": "America/Sao_Paulo",
            }
        )

        # Compare results
        assert len(df_high) == len(df_low)
        pd.testing.assert_frame_equal(df_high, df_low)

    @responses.activate
    def test_high_level_vs_low_level_with_aggregation(self):
        """Test that fetch_dataframe with aggregation produces same result as fetch_dataframe_from_query."""

        mock_data = [
            {"CCEESpotPrice.subsystem": "NORTH", "CCEESpotPrice.spot_price": 65.0},
            {"CCEESpotPrice.subsystem": "SOUTH", "CCEESpotPrice.spot_price": 70.0},
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # High-level query with aggregation
        df_high = psr.lakehouse.client.fetch_dataframe(
            table_name="ccee_spot_price",
            data_columns=["spot_price"],
            group_by=["subsystem"],
            aggregation_method="avg",
            start_reference_date="2023-05-01",
            end_reference_date="2023-05-02",
        )

        # Equivalent low-level query
        df_low = psr.lakehouse.client.fetch_dataframe_from_query(
            {
                "query_data": [
                    "CCEESpotPrice.subsystem",
                    "CCEESpotPrice.spot_price",
                ],
                "query_filters": [
                    {"column": "CCEESpotPrice.reference_date", "operator": ">=", "value": "2023-05-01"},
                    {"column": "CCEESpotPrice.reference_date", "operator": "<=", "value": "2023-05-02"},
                ],
                "group_by": {
                    "group_by_clause": ["CCEESpotPrice.subsystem"],
                    "default_aggregation_method": "avg",
                },
                "output_timezone": "America/Sao_Paulo",
            }
        )

        # Compare results
        assert len(df_high) == len(df_low)
        pd.testing.assert_frame_equal(df_high, df_low)

    @responses.activate
    def test_high_level_vs_low_level_with_order_by(self):
        """Test that fetch_dataframe with order_by produces same result as fetch_dataframe_from_query."""

        mock_data = [
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2023-05-02T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "WIND",
                "ONSPowerPlantHourlyGeneration.generation": 45000.0,
            },
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2023-05-02T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "HYDRO",
                "ONSPowerPlantHourlyGeneration.generation": 125000.0,
            },
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2023-05-01T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "WIND",
                "ONSPowerPlantHourlyGeneration.generation": 42000.0,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # High-level query with order_by
        df_high = psr.lakehouse.client.fetch_dataframe(
            table_name="ons_power_plant_hourly_generation",
            data_columns=["plant_type", "generation"],
            group_by=["reference_date", "plant_type"],
            aggregation_method="sum",
            datetime_granularity="day",
            order_by=[
                {"column": "reference_date", "direction": "desc"},
                {"column": "plant_type", "direction": "asc"},
            ],
        )

        # Equivalent low-level query
        df_low = psr.lakehouse.client.fetch_dataframe_from_query(
            {
                "query_data": [
                    "ONSPowerPlantHourlyGeneration.reference_date",
                    "ONSPowerPlantHourlyGeneration.plant_type",
                    "ONSPowerPlantHourlyGeneration.generation",
                ],
                "group_by": {
                    "group_by_clause": [
                        "ONSPowerPlantHourlyGeneration.reference_date",
                        "ONSPowerPlantHourlyGeneration.plant_type",
                    ],
                    "default_aggregation_method": "sum",
                    "datetime_granularity": "day",
                },
                "order_by": [
                    {"column": "ONSPowerPlantHourlyGeneration.reference_date", "direction": "desc"},
                    {"column": "ONSPowerPlantHourlyGeneration.plant_type", "direction": "asc"},
                ],
                "output_timezone": "America/Sao_Paulo",
            }
        )

        # Compare results - order matters here
        assert len(df_high) == len(df_low)
        pd.testing.assert_frame_equal(df_high, df_low)

    def test_fetch_dataframe_invalid_aggregation_method_raises_error(self):
        """Test that invalid aggregation method raises error."""
        with pytest.raises(LakehouseError, match="Unsupported aggregation method"):
            psr.lakehouse.client.fetch_dataframe(
                table_name="ccee_spot_price",
                data_columns=["spot_price"],
                group_by=["subsystem"],
                aggregation_method="invalid",
            )

    @responses.activate
    def test_fetch_dataframe_from_query_with_complex_query(self):
        """Test fetch_dataframe_from_query with complex query including joins, group_by, order_by, and filters."""

        # Mock data that would be returned from a join query
        mock_data = [
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-05T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTHEAST",
                "ONSEnergyLoadDaily.energy_load": 45000.5,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 12000.3,
            },
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-04T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTH",
                "ONSEnergyLoadDaily.energy_load": 32000.2,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 8500.1,
            },
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-04T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTHEAST",
                "ONSEnergyLoadDaily.energy_load": 44500.8,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 11800.7,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # Complex query with all features
        query_body = {
            "query_data": [
                "ONSEnergyLoadDaily.reference_date",
                "ONSEnergyLoadDaily.subsystem",
                "ONSEnergyLoadDaily.energy_load",
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg",
            ],
            "query_filters": [
                {
                    "column": "ONSEnergyLoadDaily.reference_date",
                    "operator": ">=",
                    "value": "2025-01-01",
                },
                {
                    "column": "ONSEnergyLoadDaily.reference_date",
                    "operator": "<=",
                    "value": "2025-01-31",
                },
            ],
            "group_by": {
                "group_by_clause": [
                    "ONSEnergyLoadDaily.reference_date",
                    "ONSEnergyLoadDaily.subsystem",
                ],
                "default_aggregation_method": "sum",
                "datetime_granularity": "day",
            },
            "order_by": [
                {
                    "column": "ONSEnergyLoadDaily.reference_date",
                    "direction": "desc",
                },
                {
                    "column": "ONSEnergyLoadDaily.subsystem",
                    "direction": "asc",
                },
            ],
            "joins": [
                {
                    "join_model": "ONSInflowEnergySubsystem",
                    "join_filters": [
                        {
                            "column": "ONSEnergyLoadDaily.reference_date",
                            "value": "ONSInflowEnergySubsystem.reference_date",
                            "operator": "=",
                        },
                        {
                            "column": "ONSEnergyLoadDaily.subsystem",
                            "value": "ONSInflowEnergySubsystem.subsystem",
                            "operator": "=",
                        },
                    ],
                    "is_outer_join": False,
                }
            ],
        }

        df = psr.lakehouse.client.fetch_dataframe_from_query(query_body)

        # Verify results
        assert len(df) == 3
        assert "ONSEnergyLoadDaily.energy_load" in df.columns
        assert "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg" in df.columns
        assert "ONSEnergyLoadDaily.subsystem" in df.columns

        # Verify data is ordered correctly (desc by date, asc by subsystem)
        assert df.iloc[0]["ONSEnergyLoadDaily.subsystem"] == "SOUTHEAST"
        assert df.iloc[1]["ONSEnergyLoadDaily.subsystem"] == "SOUTH"
        assert df.iloc[2]["ONSEnergyLoadDaily.subsystem"] == "SOUTHEAST"

        # Verify the API was called with the correct query
        assert len(responses.calls) == 1
        request_body = responses.calls[0].request.body
        # The request body should not include the internal _indices_columns
        assert b"_indices_columns" not in request_body

    @responses.activate
    def test_fetch_dataframe_with_all_features(self):
        """Test fetch_dataframe with group_by, datetime_granularity, order_by, and filters."""

        # Mock data aggregated by day
        mock_data = [
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2025-01-05T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "HYDRO",
                "ONSPowerPlantHourlyGeneration.generation": 125000.5,
            },
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2025-01-05T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "WIND",
                "ONSPowerPlantHourlyGeneration.generation": 45000.2,
            },
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2025-01-04T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "HYDRO",
                "ONSPowerPlantHourlyGeneration.generation": 120000.8,
            },
            {
                "ONSPowerPlantHourlyGeneration.reference_date": "2025-01-04T00:00:00-03:00",
                "ONSPowerPlantHourlyGeneration.plant_type": "WIND",
                "ONSPowerPlantHourlyGeneration.generation": 42000.3,
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        df = psr.lakehouse.client.fetch_dataframe(
            table_name="ons_power_plant_hourly_generation",
            data_columns=["plant_type", "generation"],
            start_reference_date="2025-01-01",
            end_reference_date="2025-01-31",
            group_by=["reference_date", "plant_type"],
            aggregation_method="sum",
            datetime_granularity="day",
            order_by=[
                {"column": "reference_date", "direction": "desc"},
                {"column": "plant_type", "direction": "asc"},
            ],
        )

        # Verify results
        assert len(df) == 4
        assert "ONSPowerPlantHourlyGeneration.generation" in df.columns
        assert "ONSPowerPlantHourlyGeneration.plant_type" in df.columns

        # Verify data is ordered correctly (desc by date, asc by plant_type)
        assert df.iloc[0]["ONSPowerPlantHourlyGeneration.plant_type"] == "HYDRO"
        assert df.iloc[1]["ONSPowerPlantHourlyGeneration.plant_type"] == "WIND"
        assert df.iloc[2]["ONSPowerPlantHourlyGeneration.plant_type"] == "HYDRO"
        assert df.iloc[3]["ONSPowerPlantHourlyGeneration.plant_type"] == "WIND"

        # Verify the API was called with correct parameters
        assert len(responses.calls) == 1
        import json

        request_body = json.loads(responses.calls[0].request.body)

        # Check query_data includes both group_by and data columns
        assert "ONSPowerPlantHourlyGeneration.reference_date" in request_body["query_data"]
        assert "ONSPowerPlantHourlyGeneration.plant_type" in request_body["query_data"]
        assert "ONSPowerPlantHourlyGeneration.generation" in request_body["query_data"]

        # Check group_by clause
        assert "group_by" in request_body
        assert request_body["group_by"]["default_aggregation_method"] == "sum"
        assert request_body["group_by"]["datetime_granularity"] == "day"
        assert "ONSPowerPlantHourlyGeneration.reference_date" in request_body["group_by"]["group_by_clause"]
        assert "ONSPowerPlantHourlyGeneration.plant_type" in request_body["group_by"]["group_by_clause"]

        # Check order_by clause
        assert "order_by" in request_body
        assert len(request_body["order_by"]) == 2
        assert request_body["order_by"][0]["column"] == "ONSPowerPlantHourlyGeneration.reference_date"
        assert request_body["order_by"][0]["direction"] == "desc"
        assert request_body["order_by"][1]["column"] == "ONSPowerPlantHourlyGeneration.plant_type"
        assert request_body["order_by"][1]["direction"] == "asc"

        # Check query_filters for date range
        assert "query_filters" in request_body
        date_filters = [f for f in request_body["query_filters"] if "reference_date" in f["column"]]
        assert len(date_filters) == 2
        assert any(f["operator"] == ">=" and f["value"] == "2025-01-01" for f in date_filters)
        assert any(f["operator"] == "<" and f["value"] == "2025-02-01" for f in date_filters)

    @responses.activate
    def test_fetch_dataframe_from_query_with_joins(self):
        """Test fetch_dataframe_from_query with joins between two tables."""

        # Mock data from joined tables
        mock_data = [
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-15T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTHEAST",
                "ONSEnergyLoadDaily.energy_load": 45000.5,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 12000.3,
                "ONSInflowEnergySubsystem.subsystem": "SOUTHEAST",
            },
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-10T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "SOUTH",
                "ONSEnergyLoadDaily.energy_load": 32000.2,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 8500.1,
                "ONSInflowEnergySubsystem.subsystem": "SOUTH",
            },
            {
                "ONSEnergyLoadDaily.reference_date": "2025-01-05T00:00:00-03:00",
                "ONSEnergyLoadDaily.subsystem": "NORTHEAST",
                "ONSEnergyLoadDaily.energy_load": 28000.8,
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg": 7200.5,
                "ONSInflowEnergySubsystem.subsystem": "NORTHEAST",
            },
        ]

        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json=make_query_response(mock_data),
            status=200,
        )

        # Query with joins and filters (no group_by or order_by)
        query_body = {
            "query_data": [
                "ONSEnergyLoadDaily.reference_date",
                "ONSEnergyLoadDaily.subsystem",
                "ONSEnergyLoadDaily.energy_load",
                "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg",
                "ONSInflowEnergySubsystem.subsystem",
            ],
            "joins": [
                {
                    "join_model": "ONSInflowEnergySubsystem",
                    "join_filters": [
                        {
                            "column": "ONSEnergyLoadDaily.reference_date",
                            "value": "ONSInflowEnergySubsystem.reference_date",
                            "operator": "=",
                        },
                        {
                            "column": "ONSEnergyLoadDaily.subsystem",
                            "value": "ONSInflowEnergySubsystem.subsystem",
                            "operator": "=",
                        },
                    ],
                    "is_outer_join": False,
                }
            ],
            "query_filters": [
                {
                    "column": "ONSEnergyLoadDaily.reference_date",
                    "operator": ">=",
                    "value": "2025-01-01",
                },
                {
                    "column": "ONSEnergyLoadDaily.reference_date",
                    "operator": "<=",
                    "value": "2025-01-31",
                },
            ],
        }

        df = psr.lakehouse.client.fetch_dataframe_from_query(query_body)

        # Verify results
        assert len(df) == 3
        assert "ONSEnergyLoadDaily.energy_load" in df.columns
        assert "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg" in df.columns
        assert "ONSEnergyLoadDaily.subsystem" in df.columns

        # Verify data values
        assert df.iloc[0]["ONSEnergyLoadDaily.subsystem"] == "SOUTHEAST"
        assert df.iloc[0]["ONSEnergyLoadDaily.energy_load"] == 45000.5
        assert df.iloc[0]["ONSInflowEnergySubsystem.gross_inflow_energy_mwavg"] == 12000.3

        # Verify the API was called correctly
        assert len(responses.calls) == 1
        import json

        request_body = json.loads(responses.calls[0].request.body)

        # Verify joins are included in the request
        assert "joins" in request_body
        assert len(request_body["joins"]) == 1
        assert request_body["joins"][0]["join_model"] == "ONSInflowEnergySubsystem"
        assert request_body["joins"][0]["is_outer_join"] is False
        assert len(request_body["joins"][0]["join_filters"]) == 2

        # Verify join filters
        join_filters = request_body["joins"][0]["join_filters"]
        assert any(
            f["column"] == "ONSEnergyLoadDaily.reference_date"
            and f["value"] == "ONSInflowEnergySubsystem.reference_date"
            and f["operator"] == "="
            for f in join_filters
        )
        assert any(
            f["column"] == "ONSEnergyLoadDaily.subsystem"
            and f["value"] == "ONSInflowEnergySubsystem.subsystem"
            and f["operator"] == "="
            for f in join_filters
        )

        # Verify query_data includes columns from both tables
        assert "ONSEnergyLoadDaily.energy_load" in request_body["query_data"]
        assert "ONSInflowEnergySubsystem.gross_inflow_energy_mwavg" in request_body["query_data"]

        # Verify query_filters for date range
        assert "query_filters" in request_body
        assert len(request_body["query_filters"]) == 2
        assert any(
            f["column"] == "ONSEnergyLoadDaily.reference_date" and f["operator"] == ">=" and f["value"] == "2025-01-01"
            for f in request_body["query_filters"]
        )
        assert any(
            f["column"] == "ONSEnergyLoadDaily.reference_date" and f["operator"] == "<=" and f["value"] == "2025-01-31"
            for f in request_body["query_filters"]
        )


class TestFetchFailureMidPagination:
    def test_failure_on_page_2_raises_error(self):
        """Test that a failure on page 2 raises instead of returning partial data."""
        from unittest.mock import patch

        page1_response = make_query_response(
            [{"reference_date": "2023-05-01T00:00:00-03:00", "subsystem": "NORTH", "value": 1}],
            page=1,
            page_size=1,
            has_next=True,
        )

        def mock_post(url, json_body, params=None, timeout=None):
            if "page" not in params:
                return page1_response
            raise LakehouseError("Request timed out")

        with patch.object(psr.lakehouse.connector, "post", side_effect=mock_post):
            with pytest.raises(LakehouseError, match="Request timed out"):
                psr.lakehouse.client.fetch_dataframe(
                    table_name="ons_energy_load_daily",
                    data_columns=["value"],
                )

    def test_timeout_on_page_1_raises_error(self):
        """Test that a timeout on the first page raises LakehouseError."""
        from unittest.mock import patch

        with patch.object(psr.lakehouse.connector, "post", side_effect=LakehouseError("Request timed out")):
            with pytest.raises(LakehouseError, match="Request timed out"):
                psr.lakehouse.client.fetch_dataframe(
                    table_name="ons_energy_load_daily",
                    data_columns=["value"],
                )


class TestSchemaEndpoints:
    @responses.activate
    def test_get_schema(self):
        """Test getting schema for a specific table using OpenAPI format."""

        # Mock OpenAPI schema response
        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer", "nullable": True},
                            "reference_date": {
                                "type": "string",
                                "format": "date-time",
                                "nullable": False,
                                "title": "Reference Date",
                                "description": "Timestamp of the spot price",
                            },
                            "subsystem": {"type": "string", "nullable": True},
                            "spot_price": {
                                "type": "number",
                                "nullable": False,
                                "title": "Spot Price",
                                "description": "Spot price in R$/MWh",
                            },
                            "updated_at": {"type": "string", "format": "date-time"},
                        },
                    }
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )

        schema = psr.lakehouse.client.get_schema("ccee_spot_price")

        assert "reference_date" in schema
        assert "spot_price" in schema
        assert schema["reference_date"]["type"] == "string"
        assert schema["reference_date"]["description"] == "Timestamp of the spot price"
        assert schema["spot_price"]["type"] == "number"

        # A table outside the plan is missing from the schema, not a KeyError.
        with pytest.raises(LakehouseError, match="list_tables"):
            psr.lakehouse.client.get_schema("ons_load_curve")

    @responses.activate
    def test_get_model_schema(self):
        """Test getting schema for a specific model (using get_schema)."""

        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer", "nullable": True},
                            "reference_date": {"type": "string", "format": "date-time"},
                            "spot_price": {"type": "number"},
                            "updated_at": {"type": "string", "format": "date-time"},
                        },
                    }
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )

        # get_model_schema not available, use get_schema instead
        schema = psr.lakehouse.client.get_schema("CCEESpotPrice")

        assert "reference_date" in schema
        assert "spot_price" in schema

    @responses.activate
    def test_list_models(self):
        """Test listing all model names (same as list_tables in current implementation)."""

        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "updated_at": {"type": "string"},
                        },
                    },
                    "ONSEnergyLoadDaily": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "updated_at": {"type": "string"},
                        },
                    },
                    "ONSStoredEnergySubsystem": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "updated_at": {"type": "string"},
                        },
                    },
                    "SomeEnum": {"enum": ["VALUE1", "VALUE2"]},
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )

        # list_models is not available, use list_tables which returns model names
        models = psr.lakehouse.client.list_tables()

        assert "CCEESpotPrice" in models
        assert "ONSEnergyLoadDaily" in models
        assert "ONSStoredEnergySubsystem" in models
        assert "SomeEnum" not in models  # Enums should be filtered out
        assert len(models) == 3

    @responses.activate
    def test_list_tables(self):
        """Test listing all table names (same as list_models)."""

        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "updated_at": {"type": "string"},
                        },
                    },
                    "ONSEnergyLoadDaily": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "deleted_at": {"type": "string"},
                        },
                    },
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )

        tables = psr.lakehouse.client.list_tables()

        assert "CCEESpotPrice" in tables
        assert "ONSEnergyLoadDaily" in tables

    @responses.activate
    def test_get_table_columns(self):
        """Test getting column names for a table as a list."""

        mock_openapi = {
            "components": {
                "schemas": {
                    "CCEESpotPrice": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "reference_date": {"type": "string", "format": "date-time", "nullable": False},
                            "spot_price": {"type": "number"},
                            "updated_at": {"type": "string"},
                        },
                    }
                }
            }
        }

        responses.add(
            responses.GET,
            "https://test-api.example.com/openapi.json",
            json=mock_openapi,
            status=200,
        )

        columns = psr.lakehouse.client.get_table_columns("ccee_spot_price")

        assert isinstance(columns, list)
        assert len(columns) == 4
        assert "reference_date" in columns
        assert "spot_price" in columns
        assert "id" in columns
        assert "updated_at" in columns


class TestLastUpdated:
    URL = "https://test-api.example.com/query/last-updated/ONSPowerPlantHourlyGeneration"

    @responses.activate
    def test_last_updated(self):
        """One call for a short range, on the model name, each day as its local midnight in the table's zone."""
        responses.add(
            responses.GET,
            self.URL,
            json={
                "column": "reference_date",
                "timezone": "America/Santiago",
                "days": [
                    # Chile moves its clocks forward at 2025-09-07's midnight, so the days carry different
                    # offsets, and that day starts at 01:00: the server names it with the offset before
                    {"date": "2025-09-06T00:00:00-04:00", "last_updated_at": "2025-12-19T03:00:00Z"},
                    {"date": "2025-09-07T00:00:00-04:00", "last_updated_at": "2025-12-19T03:00:00Z"},
                    {"date": "2025-09-08T00:00:00-03:00", "last_updated_at": "2025-12-19T03:00:00Z"},
                ],
            },
        )

        df = psr.lakehouse.client.last_updated("ons_power_plant_hourly_generation", "2025-09-01", "2025-09-30")

        assert responses.calls[0].request.params == {"since": "2025-09-01", "until": "2025-09-30"}
        assert list(df.columns) == ["date", "last_updated_at"]
        assert df["date"].tolist() == [
            pd.Timestamp("2025-09-06", tz="America/Santiago"),
            pd.Timestamp("2025-09-07 01:00", tz="America/Santiago"),
            pd.Timestamp("2025-09-08", tz="America/Santiago"),
        ]
        assert df["last_updated_at"].iloc[0] == pd.Timestamp("2025-12-19T03:00:00", tz="UTC")
        assert df.attrs == {"column": "reference_date", "timezone": "America/Santiago"}

    @responses.activate
    def test_last_updated_plain_dates_stay_naive(self):
        """A table of plain dates has no zone to cut its days in."""
        responses.add(
            responses.GET,
            self.URL,
            json={
                "column": "delivery_date",
                "timezone": None,
                "days": [{"date": "2025-10-01", "last_updated_at": "2025-12-19T03:00:00Z"}],
            },
        )

        df = psr.lakehouse.client.last_updated("ons_power_plant_hourly_generation", "2025-10-01", "2025-10-31")

        assert df["date"].tolist() == [pd.Timestamp("2025-10-01")]
        assert df.attrs == {"column": "delivery_date", "timezone": None}

    @responses.activate
    def test_last_updated_splits_long_ranges_into_90_days(self):
        """The API refuses more than 90 days per call, so a year takes five."""
        responses.add(responses.GET, self.URL, json={"column": "reference_date", "timezone": "UTC", "days": []})

        df = psr.lakehouse.client.last_updated("ons_power_plant_hourly_generation", "2025-01-01", "2025-12-31")

        assert [call.request.params for call in responses.calls] == [
            {"since": "2025-01-01", "until": "2025-03-31"},
            {"since": "2025-04-01", "until": "2025-06-29"},
            {"since": "2025-06-30", "until": "2025-09-27"},
            {"since": "2025-09-28", "until": "2025-12-26"},
            {"since": "2025-12-27", "until": "2025-12-31"},
        ]
        assert df.empty
        assert list(df.columns) == ["date", "last_updated_at"]

    def test_last_updated_since_after_until_raises(self):
        with pytest.raises(LakehouseError, match="after 'until'"):
            psr.lakehouse.client.last_updated("ons_power_plant_hourly_generation", "2025-10-31", "2025-10-01")


class TestFetchRegistry:
    @responses.activate
    def test_fetch_registry_returns_one_row_per_entity_with_its_codes(self):
        import json

        mock_data = [
            {
                "PSRONSEntity.id": 2,
                "PSRONSLabel.value": "BORGO",
                "PSRONSIdentifier.kind": "ONS_ID",
                "PSRONSIdentifier.value": "BAUEBR",
            },
            {
                "PSRONSEntity.id": 2,
                "PSRONSLabel.value": "BORGO",
                "PSRONSIdentifier.kind": "CEG_CORE",
                "PSRONSIdentifier.value": "030837",
            },
            {
                "PSRONSEntity.id": 1,
                "PSRONSLabel.value": "SAO DOMINGOS III",
                "PSRONSIdentifier.kind": "ONS_ID",
                "PSRONSIdentifier.value": "RNSDO3",
            },
            # An entity with no preferred code: the outer join leaves its identifier columns empty.
            {
                "PSRONSEntity.id": 3,
                "PSRONSLabel.value": None,
                "PSRONSIdentifier.kind": None,
                "PSRONSIdentifier.value": None,
            },
        ]
        responses.add(
            responses.POST, "https://test-api.example.com/query/", json=make_query_response(mock_data), status=200
        )

        df = psr.lakehouse.client.fetch_registry("ons", "generator")

        body = json.loads(responses.calls[0].request.body)
        assert body["query_filters"] == [{"column": "PSRONSEntity.kind", "value": "GENERATOR", "operator": "="}]
        assert [join["join_model"] for join in body["joins"]] == ["PSRONSLabel", "PSRONSIdentifier"]
        assert all(join["is_outer_join"] for join in body["joins"])
        assert {"column": "PSRONSLabel.is_preferred", "value": "true", "operator": "="} in body["joins"][0][
            "join_filters"
        ]

        assert list(df.columns) == ["entity_id", "name", "ceg_core", "ons_id"]
        assert df["entity_id"].tolist() == [1, 2, 3]
        assert df.loc[1].to_dict() == {"entity_id": 2, "name": "BORGO", "ceg_core": "030837", "ons_id": "BAUEBR"}
        assert pd.isna(df.loc[0, "ceg_core"]) and pd.isna(df.loc[2, "ons_id"])

    @responses.activate
    def test_fetch_registry_with_no_entities_is_empty(self):
        responses.add(
            responses.POST,
            "https://test-api.example.com/query/",
            json={
                "data": {
                    "columns": [
                        "PSRONSEntity.id",
                        "PSRONSLabel.value",
                        "PSRONSIdentifier.kind",
                        "PSRONSIdentifier.value",
                    ],
                    "rows": [],
                },
                "pagination": {"has_next": False},
            },
            status=200,
        )

        df = psr.lakehouse.client.fetch_registry("ons", "company")

        assert df.empty and list(df.columns) == ["entity_id", "name"]

    @responses.activate
    def test_fetch_registry_relations_names_both_ends(self):
        import json

        parents = [
            {
                "PSRONSRelation.id": 10,
                "PSRONSRelation.parent_id": 100,
                "PSRONSRelation.child_id": 1,
                "PSRONSRelation.is_current": True,
                "PSRONSLabel.value": "CJU_BAECLA",
            },
            {
                "PSRONSRelation.id": 11,
                "PSRONSRelation.parent_id": 100,
                "PSRONSRelation.child_id": 2,
                "PSRONSRelation.is_current": True,
                "PSRONSLabel.value": "CJU_BAECLA",
            },
        ]
        children = [
            {"PSRONSRelation.id": 11, "PSRONSLabel.value": "BORGO"},
            {"PSRONSRelation.id": 10, "PSRONSLabel.value": "SAO DOMINGOS III"},
        ]
        for data in (parents, children):
            responses.add(
                responses.POST, "https://test-api.example.com/query/", json=make_query_response(data), status=200
            )

        df = psr.lakehouse.client.fetch_registry_relations("ons", "plant_set_member")

        parent_body, child_body = (json.loads(call.request.body) for call in responses.calls)
        assert parent_body["query_filters"] == [
            {"column": "PSRONSRelation.kind", "value": "PLANT_SET_MEMBER", "operator": "="},
            {"column": "PSRONSRelation.is_current", "value": "true", "operator": "="},
        ]
        assert parent_body["joins"][0]["join_filters"][0]["column"] == "PSRONSRelation.parent_id"
        assert child_body["joins"][0]["join_filters"][0]["column"] == "PSRONSRelation.child_id"
        assert child_body["query_filters"] == parent_body["query_filters"]

        assert df.to_dict("records") == [
            {
                "parent_id": 100,
                "parent_name": "CJU_BAECLA",
                "child_id": 1,
                "child_name": "SAO DOMINGOS III",
                "is_current": True,
            },
            {"parent_id": 100, "parent_name": "CJU_BAECLA", "child_id": 2, "child_name": "BORGO", "is_current": True},
        ]

    @responses.activate
    def test_fetch_registry_relations_with_history_does_not_filter_on_is_current(self):
        import json

        for columns in (
            ["PSRONSRelation.id", "PSRONSRelation.parent_id", "PSRONSRelation.child_id", "PSRONSRelation.is_current"],
            ["PSRONSRelation.id"],
        ):
            responses.add(
                responses.POST,
                "https://test-api.example.com/query/",
                json={
                    "data": {"columns": [*columns, "PSRONSLabel.value"], "rows": []},
                    "pagination": {"has_next": False},
                },
                status=200,
            )

        df = psr.lakehouse.client.fetch_registry_relations("ons", "plant_set_member", current_only=False)

        assert df.empty and list(df.columns) == ["parent_id", "parent_name", "child_id", "child_name", "is_current"]

        body = json.loads(responses.calls[0].request.body)
        assert body["query_filters"] == [
            {"column": "PSRONSRelation.kind", "value": "PLANT_SET_MEMBER", "operator": "="}
        ]
