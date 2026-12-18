import math
import unittest
from datetime import datetime, timezone
from unittest import mock

from core import skills_travel as st
from core import travel as travel_mod


class NonFiniteShapes(unittest.TestCase):
    def test_journey_rejects_non_finite(self):
        for bad in (float("inf"), float("nan"), "inf", "-inf"):
            out = st.journey_time(bad, 60)
            self.assertIn("I need numbers", out)
            out = st.journey_time(100, bad)
            self.assertIn("I need numbers", out)

    def test_journey_overflow_refused_plainly(self):
        out = st.journey_time(1e308, 1e-308)
        self.assertIn("too large to state honestly", out)

    def test_journey_stop_bounds(self):
        self.assertIn("more stops than a journey can hold",
                      st.journey_time(100, 50, 1001, 10))
        self.assertIn("more stops than a journey can hold",
                      st.journey_time(100, 50, 2, 1441))
        self.assertIn("whole numbers",
                      st.journey_time(100, 50, float("inf"), 10))

    def test_journey_tiny_is_not_no_time(self):
        out = st.journey_time(0.001, 60)
        self.assertIn("less than a minute", out)
        self.assertNotIn("no time at all", out)

    def test_fuel_rejects_non_finite_and_overflow(self):
        self.assertIn("I need numbers",
                      st.fuel_cost_split(float("inf"), 15, 100))
        self.assertIn("I need numbers",
                      st.fuel_cost_split(100, 15, float("nan")))
        self.assertIn("too large to state honestly",
                      st.fuel_cost_split(1e308, 1e-308, 100))
        self.assertIn("more people than a fuel split can hold",
                      st.fuel_cost_split(100, 15, 100, 10001))

    def test_speed_solver_rejects_non_finite(self):
        for mode in ("solve_time", "solve_distance", "solve_speed"):
            self.assertIn("Both values have to be numbers",
                          st.speed_distance_time(mode, float("inf"), 2))
        self.assertIn("too large to state honestly",
                      st.speed_distance_time("solve_distance", 1e308, 1e308))
        self.assertIn("too large to state honestly",
                      st.speed_distance_time("solve_speed", 1e308, 1e-308))


class ArgumentShapes(unittest.TestCase):
    def test_non_string_shapes_refuse_not_raise(self):
        self.assertIn("plain words", st.trip_countdown(5, "2027-01-01"))
        self.assertIn("couldn't read that date",
                      st.trip_countdown("Goa", 20270101))
        self.assertIn("HH:MM", st.layover_time(1435, "17:05"))
        self.assertIn("city name",
                      st.timezone_meeting_planner("15:30", 5, "London"))
        self.assertIn("comma-separated",
                      st.timezone_meeting_planner("15:30", "Mumbai", 5))
        self.assertIn("couldn't read that date", st.moon_phase(5))
        self.assertIn("couldn't read that date",
                      st.sunrise_sunset(19, 72, 5))
        self.assertIn("Tell me what to solve for",
                      st.speed_distance_time(5, 1, 2))

    def test_destination_cannot_forge_lines(self):
        out = st.trip_countdown("Goa\nForged: yes", "2027-01-01")
        self.assertNotIn("\n", out)
        out = st.trip_countdown("x" * 500, "2027-01-01")
        self.assertLess(len(out), 300)

    def test_layover_echo_is_normalised(self):
        out = st.layover_time("9:05", "17:05")
        self.assertIn("09:05", out)
        self.assertIn("17:05", out)


class BearingAndDistance(unittest.TestCase):
    def test_bearing_never_shows_360(self):
        out = st.compass_bearing(0, 0, 10, -0.05)
        self.assertIn("bearing of 0", out)
        self.assertNotIn("360", out)

    def test_antipodal_bearing_disclosed_ill_defined(self):
        out = st.compass_bearing(10, 20, -10, -160)
        self.assertIn("ill-defined", out)
        out = st.compass_bearing(19.07, 72.87, 28.61, 77.20)
        self.assertNotIn("ill-defined", out)

    def test_distance_still_honest(self):
        out = st.distance_between(19.07, 72.87, 28.61, 77.20)
        self.assertIn("crow flies", out)
        self.assertIn("longer", out)


class SunriseHonesty(unittest.TestCase):
    def test_day_wrap_disclosed(self):
        out = st.sunrise_sunset(0, -180, "2026-06-21", 14)
        self.assertIn("next calendar day", out)

    def test_matching_offset_no_wrap_note(self):
        out = st.sunrise_sunset(19.07, 72.87, "2026-12-21", 5.5)
        self.assertNotIn("calendar day", out)
        self.assertIn("UTC+5:30", out)


class _FixedDatetime(datetime):
    fixed = None

    @classmethod
    def now(cls, tz=None):
        return cls.fixed.astimezone(tz) if tz else cls.fixed


class TimezonePlannerHonesty(unittest.TestCase):
    def test_ambiguous_target_not_called_unknown(self):
        def fake_resolve(city):
            if city == "Springfield":
                return None, ("'Springfield' matches more than one "
                              "timezone: A, B. Which one did you mean?")
            return "Europe/London", None

        with mock.patch.object(st, "_resolve_zone", fake_resolve):
            out = st.timezone_meeting_planner(
                "15:30", "London", "Springfield, London")
        self.assertIn("match more than one timezone", out)
        self.assertIn("did not guess", out)
        self.assertNotIn("couldn't find a timezone for: Springfield",
                         out)

    def test_all_targets_unknown_refuses_with_detail(self):
        out = st.timezone_meeting_planner("15:30", "Mumbai", "Atlantis")
        self.assertIn("couldn't convert to any", out)
        self.assertIn("Atlantis", out)
        self.assertNotIn("today is:", out)

    def test_dst_gap_time_refused(self):
        _FixedDatetime.fixed = datetime(
            2026, 3, 8, 12, 0, tzinfo=timezone.utc)
        with mock.patch.object(st, "datetime", _FixedDatetime):
            out = st.timezone_meeting_planner(
                "02:30", "New York", "London")
        self.assertIn("does not happen", out)
        self.assertIn("daylight saving", out)

    def test_dst_fold_time_disclosed(self):
        _FixedDatetime.fixed = datetime(
            2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        with mock.patch.object(st, "datetime", _FixedDatetime):
            out = st.timezone_meeting_planner(
                "01:30", "New York", "London")
        self.assertIn("happens twice", out)
        self.assertIn("first one", out)


class LegBoundsAndContinuity(unittest.TestCase):
    def test_discontinuous_legs_disclosed(self):
        plan = travel_mod.build_door_to_door([
            {"origin": "Home", "destination": "Airport"},
            {"origin": "Delhi", "destination": "Hotel"},
        ])
        self.assertTrue(plan["ok"])
        self.assertEqual(len(plan["gaps"]), 1)
        self.assertEqual(plan["gaps"][0]["kind"], "discontinuous")
        self.assertEqual(plan["gaps"][0]["from"], "Airport")
        self.assertEqual(plan["gaps"][0]["to"], "Delhi")
        self.assertIn("do not join up", plan["note"])

    def test_continuous_legs_no_gaps(self):
        plan = travel_mod.build_door_to_door([
            {"origin": "Home", "destination": "Airport "},
            {"origin": "airport", "destination": "Hotel"},
        ])
        self.assertEqual(plan["gaps"], [])
        self.assertNotIn("do not join up", plan["note"])

    def test_same_origin_destination_disclosed(self):
        trip = travel_mod.build_trip([
            {"origin": "Home", "destination": "home"},
        ])
        self.assertEqual(trip["gaps"][0]["kind"],
                         "same_origin_destination")

    def test_waypoint_and_label_bounds(self):
        legs = [{"origin": f"A{i}", "destination": f"A{i + 1}"}
                for i in range(51)]
        plan = travel_mod.build_door_to_door(legs)
        self.assertFalse(plan["ok"])
        self.assertIn("50 waypoints", plan["reason"])
        plan = travel_mod.build_door_to_door([
            {"origin": "x" * 1001, "destination": "B"}])
        self.assertFalse(plan["ok"])
        self.assertIn("too long", plan["reason"])

    def test_control_characters_refused(self):
        plan = travel_mod.build_door_to_door([
            {"origin": "A\nForged", "destination": "B"}])
        self.assertFalse(plan["ok"])
        self.assertIn("control characters", plan["reason"])

    def test_label_list_bound(self):
        desc = travel_mod.build_trip(
            [{"origin": "A", "destination": "B"}],
            pack_items=[f"item{i}" for i in range(201)])
        self.assertFalse(desc["ok"])
        self.assertIn("up to 200", desc["reason"])


if __name__ == "__main__":
    unittest.main()
