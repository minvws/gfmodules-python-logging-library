import pytest

from gfmodules.logging.context import (
    CLIENT_TRACE_ID_HEADER,
    CORRELATION_ID_HEADER,
    STANDARD_FIELDS,
    UNSET,
    USER_AGENT_HEADER,
    ContextField,
    always_kept_field_names,
    bind_context,
    bind_request_values,
    collect_context,
    correlation_headers,
    extract_context,
    register_context_fields,
    registered_field_names,
    registered_fields,
    sanitize_free_text,
    sanitize_header_value,
    sanitize_identifier,
    set_context,
)
from gfmodules.logging.strict import set_strict_fields

TENANT_ID = ContextField(name="tenant_id", header="X-Tenant-Id")
USER_ID = ContextField(name="user_id", header=None)


@pytest.fixture(autouse=True)
def reset_registry() -> None:
    register_context_fields(())


class TestRegistration:
    def test_standard_fields_are_registered_by_default(self) -> None:
        assert registered_fields() == STANDARD_FIELDS

    def test_extras_are_appended_after_the_standard_fields(self) -> None:
        register_context_fields((TENANT_ID,))

        assert registered_fields() == (*STANDARD_FIELDS, TENANT_ID)

    def test_the_registered_names_cover_the_standard_fields_and_the_extras(self) -> None:
        register_context_fields((TENANT_ID,))

        assert registered_field_names() == {field.name for field in STANDARD_FIELDS} | {"tenant_id"}

    def test_an_extra_is_always_kept_only_when_it_says_so(self) -> None:
        caller = ContextField(name="caller_id", header="X-Caller-Id", always_keep=True)
        register_context_fields((TENANT_ID, caller))

        assert always_kept_field_names() == {field.name for field in STANDARD_FIELDS} | {"caller_id"}

    def test_registering_replaces_the_previous_extras(self) -> None:
        register_context_fields((TENANT_ID,))
        register_context_fields(())

        assert registered_fields() == STANDARD_FIELDS

    def test_rejects_an_extra_that_shadows_a_standard_field(self) -> None:
        shadowing = ContextField(name="request_id", header="X-Something")
        args = (shadowing,)

        with pytest.raises(ValueError, match="request_id"):
            register_context_fields(args)

    def test_rejects_duplicate_extras(self) -> None:
        args = (TENANT_ID, TENANT_ID)

        with pytest.raises(ValueError, match="tenant_id"):
            register_context_fields(args)


class TestCollectContext:
    def test_is_empty_when_nothing_is_bound(self) -> None:
        assert collect_context() == {}

    def test_omits_fields_left_unset(self) -> None:
        with bind_context({"request_id": "abc", "ip": UNSET}):
            assert collect_context() == {"request_id": "abc"}

    def test_preserves_the_declared_field_order(self) -> None:
        register_context_fields((TENANT_ID,))
        bound = {
            "tenant_id": "t-1",
            "method": "GET",
            "request_id": "abc",
            "endpoint": "/x",
            "ip": "127.0.0.1",
            "client_trace_id": "trace",
            "correlation_id": "corr",
        }

        with bind_context(bound):
            assert list(collect_context()) == [
                "request_id",
                "ip",
                "client_trace_id",
                "correlation_id",
                "endpoint",
                "method",
                "tenant_id",
            ]

    def test_ignores_values_for_fields_that_are_not_registered(self) -> None:
        with bind_context({"request_id": "abc", "tenant_id": "t-1"}):
            assert collect_context() == {"request_id": "abc"}


class TestSetContext:
    def test_adds_to_the_binding_for_as_long_as_it_lasts(self) -> None:
        register_context_fields((TENANT_ID,))

        with bind_context({"request_id": "abc"}):
            set_context({"tenant_id": "t-1"})
            assert collect_context() == {"request_id": "abc", "tenant_id": "t-1"}

        assert collect_context() == {}

    def test_leaves_the_mapping_that_was_bound_alone(self) -> None:
        bound = {"request_id": "abc"}

        with bind_context(bound):
            set_context({"tenant_id": "t-1"})

        assert bound == {"request_id": "abc"}

    def test_adds_to_the_request_values(self) -> None:
        request = {"request_id": "abc"}

        with bind_request_values(request):
            set_context({"user_id": "u-1"})

        assert request == {"request_id": "abc", "user_id": "u-1"}

    def test_outlasts_a_block_opened_inside_the_request(self) -> None:
        register_context_fields((TENANT_ID, USER_ID))

        with bind_request_values({"request_id": "abc"}):
            with bind_context({"tenant_id": "t-1"}):
                set_context({"user_id": "u-1"})
                assert collect_context() == {"tenant_id": "t-1", "user_id": "u-1"}
            assert collect_context() == {"request_id": "abc", "user_id": "u-1"}

    @pytest.mark.parametrize("name", [field.name for field in STANDARD_FIELDS])
    def test_refuses_the_fields_the_middleware_sets(self, name: str) -> None:
        with bind_context({}), pytest.raises(ValueError, match=name):
            set_context({name: "x"})

    def test_refuses_an_undeclared_field_with_strict_fields_on(self) -> None:
        set_strict_fields(True)

        with bind_context({}), pytest.raises(ValueError, match="organisation_id"):
            set_context({"organisation_id": "o-1"})

    def test_ignores_an_undeclared_field_with_strict_fields_off(self) -> None:
        with bind_context({"request_id": "abc"}):
            set_context({"organisation_id": "o-1"})
            assert collect_context() == {"request_id": "abc"}

    def test_does_nothing_when_nothing_is_bound(self) -> None:
        register_context_fields((TENANT_ID,))

        set_context({"tenant_id": "t-1"})

        assert collect_context() == {}


class TestBindContext:
    def test_restores_the_previous_context_on_exit(self) -> None:
        with bind_context({"request_id": "outer"}):
            with bind_context({"request_id": "inner"}):
                assert collect_context() == {"request_id": "inner"}
            assert collect_context() == {"request_id": "outer"}
        assert collect_context() == {}

    def test_restores_the_previous_context_when_the_body_raises(self) -> None:
        with bind_context({"request_id": "abc"}), pytest.raises(RuntimeError):
            raise RuntimeError("boom")

        assert collect_context() == {}


class TestExtractContext:
    def test_reads_declared_headers_and_sanitizes_them(self) -> None:
        register_context_fields((TENANT_ID,))
        headers = {CLIENT_TRACE_ID_HEADER: "trace/../1", "X-Tenant-Id": "t 1!"}

        extracted = extract_context(headers)

        assert extracted["client_trace_id"] == "trace1"
        assert extracted["tenant_id"] == "t1"

    def test_uses_unset_for_headers_that_are_absent(self) -> None:
        assert extract_context({})["correlation_id"] == UNSET

    def test_reads_the_user_agent_without_mangling_it(self) -> None:
        headers = {USER_AGENT_HEADER: "Mozilla/5.0 (X11; Linux x86_64)"}

        assert extract_context(headers)["user_agent"] == "Mozilla/5.0 (X11; Linux x86_64)"

    def test_a_user_agent_cannot_forge_a_log_line(self) -> None:
        headers = {USER_AGENT_HEADER: "curl/8.0\n2026-01-01 INFO forged"}

        assert extract_context(headers)["user_agent"] == "curl/8.02026-01-01 INFO forged"

    def test_skips_fields_that_have_no_header(self) -> None:
        assert "endpoint" not in extract_context({})

    def test_can_leave_a_declared_field_unsanitized(self) -> None:
        register_context_fields((ContextField(name="raw", header="X-Raw", sanitize=False),))

        assert extract_context({"X-Raw": "a b/c"})["raw"] == "a b/c"

    def test_header_lookup_is_case_insensitive_for_mappings_that_are_not(self) -> None:
        assert extract_context({"x-client-trace-id": "trace"})["client_trace_id"] == "trace"


class TestSanitizeHeaderValue:
    def test_strips_characters_outside_the_safe_set(self) -> None:
        assert sanitize_header_value("ab/c d_1-2") == "abcd_1-2"

    def test_truncates_to_64_characters(self) -> None:
        assert sanitize_header_value("a" * 100) == "a" * 64

    def test_falls_back_to_unset_when_nothing_survives(self) -> None:
        assert sanitize_header_value("///") == UNSET


class TestSanitizeIdentifier:
    def test_keeps_the_type_separator(self) -> None:
        assert sanitize_identifier("oin:00000099000000001000") == "oin:00000099000000001000"

    def test_strips_characters_outside_the_safe_set(self) -> None:
        assert sanitize_identifier("ura:1234 5678\n/") == "ura:12345678"

    def test_truncates_to_64_characters(self) -> None:
        assert sanitize_identifier("a" * 100) == "a" * 64

    def test_falls_back_to_unset_when_nothing_survives(self) -> None:
        assert sanitize_identifier("///") == UNSET


class TestSanitizeFreeText:
    def test_keeps_the_punctuation_a_user_agent_needs(self) -> None:
        assert sanitize_free_text("Mozilla/5.0 (X11; Linux x86_64)") == "Mozilla/5.0 (X11; Linux x86_64)"

    def test_strips_the_control_characters_that_would_forge_a_line(self) -> None:
        assert sanitize_free_text("a\nb\tc\x00d\x7f") == "abcd"

    def test_truncates_to_256_characters(self) -> None:
        assert sanitize_free_text("a" * 300) == "a" * 256

    def test_falls_back_to_unset_when_nothing_survives(self) -> None:
        assert sanitize_free_text("\n\t") == UNSET


class TestCorrelationHeaders:
    def test_is_empty_when_nothing_is_bound(self) -> None:
        assert correlation_headers() == {}

    def test_propagates_a_bound_correlation_id(self) -> None:
        with bind_context({"correlation_id": "corr-1"}):
            assert correlation_headers() == {CORRELATION_ID_HEADER: "corr-1"}

    def test_propagates_the_client_trace_id_too_so_a_trace_survives_the_hop(self) -> None:
        with bind_context({"correlation_id": "corr-1", "client_trace_id": "trace-1"}):
            assert correlation_headers() == {
                CORRELATION_ID_HEADER: "corr-1",
                CLIENT_TRACE_ID_HEADER: "trace-1",
            }

    def test_omits_whichever_of_the_two_is_unset(self) -> None:
        with bind_context({"client_trace_id": "trace-1"}):
            assert correlation_headers() == {CLIENT_TRACE_ID_HEADER: "trace-1"}


class TestStandardFields:
    def test_the_ip_is_not_read_from_a_header(self) -> None:
        """X-Forwarded-For is caller controlled; the middleware decides whether to trust it."""
        ip = next(field for field in STANDARD_FIELDS if field.name == "ip")

        assert ip.header is None
        assert "ip" not in extract_context({"X-Forwarded-For": "203.0.113.7"})

    def test_the_always_kept_fields_are_request_and_correlation_metadata(self) -> None:
        assert always_kept_field_names() == {
            "request_id",
            "ip",
            "user_agent",
            "client_trace_id",
            "correlation_id",
            "scope",
            "endpoint",
            "method",
        }

    def test_the_user_agent_is_read_from_its_header(self) -> None:
        user_agent = next(field for field in STANDARD_FIELDS if field.name == "user_agent")

        assert user_agent.header == USER_AGENT_HEADER
