"""The one place the tool census is pinned.

Every test that asserts a census number imports it from here, so
adding or removing a tool, a parameter, a resident promotion or a
classification breaks tests/test_census_guard.py alone. Update the
numbers here, in the same change that moves the census, after
measuring the live registry. Never copy a census number into a
test as a literal.
"""

TOOL_COUNT = 934
PARAM_COUNT = 2468
READ_COUNT = 440
FREE_COUNT = 232
CONFIRM_COUNT = 262
EFFECTFUL_COUNT = 494
GROUPED_COUNT = 934
CLOSED_SCHEMA_COUNT = 933
CORE_RESIDENT_COUNT = 62
DESKTOP_RESIDENT_COUNT = 108
ROUTER_COUNT = 11
ASSISTANT_OFFERED_COUNT = 74
FULL_OFFERED_COUNT = 74
DESKTOP_OFFERED_COUNT = 120
DESKTOP_PAYLOAD_BYTES = 209453
ASSISTANT_PAYLOAD_BYTES = 139091
FULL_PAYLOAD_BYTES = 159045
