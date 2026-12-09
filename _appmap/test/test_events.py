"""
Test event functionality
"""
import gc
import re
from functools import partial
from queue import Queue
from threading import Thread

import pytest

import appmap
from _appmap import generation
from _appmap.event import CallEvent, _EventIds


# pylint: disable=import-error
def test_per_thread_id():
    """thread ids should be constant for a  thread"""
    assert _EventIds.get_thread_id() == _EventIds.get_thread_id()


def test_thread_ids():
    """thread ids should be different per thread"""

    tids = Queue()

    def add_thread_id(q):
        tid = _EventIds.get_thread_id()
        q.put(tid)

    t = partial(add_thread_id, tids)
    threads = [Thread(target=t) for _ in range(5)]
    list(map(Thread.start, threads))
    list(map(Thread.join, threads))

    assert not tids.empty()

    all_tids = [tids.get() for _ in range(tids.qsize())]
    assert len(set(all_tids)) == len(all_tids)  # Should all be unique


@pytest.mark.appmap_enabled
@pytest.mark.usefixtures("with_data_dir")
class TestEvents:
    def test_recursion_protection(self):
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            ExampleClass().instance_method()

        # If we get here, recursion protection for rendering the receiver
        # is working
        assert True

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "true"})
    def test_when_str_raises(self, mocker):
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            param = mocker.Mock()
            param.__str__ = mocker.Mock(side_effect=Exception)
            param.__repr__ = mocker.Mock(return_value="param.__repr__")

            ExampleClass().instance_with_param(param)

        assert len(r.events) > 0
        expected_value = "param.__repr__"
        actual_value = r.events[0].parameters[0]["value"]
        assert expected_value == actual_value

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "true"})
    def test_when_both_raise(self, mocker):
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            param = mocker.Mock()
            param.__str__ = mocker.Mock(side_effect=Exception)
            param.__repr__ = mocker.Mock(side_effect=Exception)

            ExampleClass().instance_with_param(param)

        expected_re = r"<.*? object at .*?>"
        actual_value = r.events[0].parameters[0]["value"]
        assert re.fullmatch(expected_re, actual_value)

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "false"})
    def test_when_display_disabled(self, mocker):
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            param = mocker.MagicMock()

            # unittest.mock.MagicMock doesn't mock __repr__ by default
            param.__repr__ = mocker.Mock()

            ExampleClass().instance_with_param(param)

            param.__str__.assert_not_called()

            # The reason MagicMock doesn't mock __repr__ is because it
            # uses it. If APPMAP_DISPLAY_PARAMS is functioning
            # correctly, __repr__ will only be called once, by
            # MagicMock. (If it's broken, we may not get here at all,
            # because the assertion above may fail.)
            param.__repr__.assert_called_once_with()

    def test_describe_return_value_recursion_protection(self):
        r = appmap.Recording()
        with r:
            # pylint: disable=import-outside-toplevel
            from example_class import ExampleClass

            ExampleClass().return_self()
        # There should be no event for method another_method which is called by __repr__.
        assert [e.method_id for e in r.events if e.event == "call" and hasattr(e, "method_id")] == [
            "return_self"
        ]

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": None})
    def test_labeled_params_displayed_by_default(self):
        """When display_params is 'labeled' (default),
        labeled functions should still have their params displayed via repr()."""
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            result = ExampleClass().labeled_method_with_param("hello")
            ExampleClass().instance_with_param("hello")

        assert result == "hello"
        call_event = r.events[0]
        # Parameter value should be the raw string, not repr-quoted
        assert call_event.parameters[0]["value"] == "hello"
        # Return value should also be displayed
        return_event = r.events[1]
        assert return_event.return_value["value"] == "hello"

        # Unlabeled method should not have its params displayed, even in the same recording
        call_event_unlabeled = r.events[2]
        assert "object at" in call_event_unlabeled.parameters[0]["value"]

    @pytest.mark.appmap_enabled(
        env={
            "APPMAP_DISPLAY_PARAMS": "false",
        }
    )
    def test_labeled_params_not_displayed_when_disabled(self):
        """When display_params is off, labeled functions should NOT have their params displayed."""
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            ExampleClass().labeled_method_with_param("hello")

        call_event = r.events[0]
        # Parameter value should be the opaque object string
        assert "object at" in call_event.parameters[0]["value"]

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "true"})
    def test_module_bound_method_params(self):
        """A module function that's a bound method doesn't record what it's bound to as an
        argument."""
        r = appmap.Recording()
        with r:
            import example_class  # pylint: disable=import-outside-toplevel

            example_class.greet("Bob")

        call_event = r.events[0]
        assert call_event.method_id == "greet"
        assert call_event.receiver is None
        assert [(p["name"], p["value"]) for p in call_event.parameters] == [("name", "Bob")]

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "true"})
    def test_module_function_assigned_to_class_params(self):
        """A module function made a method of a class after it was instrumented records the
        instance it's called on as its first argument."""
        import example_class  # pylint: disable=import-outside-toplevel

        class Consumer:
            handler = example_class.handler

        r = appmap.Recording()
        with r:
            Consumer().handler("Bob")

        call_event = r.events[0]
        assert call_event.method_id == "handler"
        assert [(p["name"], p["class"]) for p in call_event.parameters] == [
            ("self", f"{__name__}.{Consumer.__qualname__}"),
            ("name", "builtins.str"),
        ]

    @pytest.mark.appmap_enabled(env={"APPMAP_DISPLAY_PARAMS": "labeled"})
    def test_unlabeled_params_not_displayed(self):
        """When display_params is 'labeled', unlabeled functions should NOT
        have their params displayed."""
        r = appmap.Recording()
        with r:
            from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

            ExampleClass().instance_with_param("hello")

        call_event = r.events[0]
        # Parameter value should be the opaque object string
        assert "object at" in call_event.parameters[0]["value"]

    def test_events_freed(self):
        """Events aren't kept alive after the next recording starts."""

        def live_calls():
            gc.collect()
            return sum(
                1
                for o in gc.get_objects()
                if type(o) is CallEvent and o.method_id == "instance_method"
            )

        from example_class import ExampleClass  # pylint: disable=import-outside-toplevel

        before = live_calls()
        r = appmap.Recording()
        with r:
            for _ in range(10):
                ExampleClass().instance_method()
        generation.dump(r)
        assert live_calls() == before + 10
        del r

        # The recorder keeps the events until the next recording starts.
        with appmap.Recording():
            pass
        assert live_calls() == before

    # There should be an exception return event generated even when the raised exception is a
    # BaseException.
    def test_exception_event_with_base_exception(self):
        r = appmap.Recording()
        with r:
            # pylint: disable=import-outside-toplevel
            from example_class import ExampleClass

            try:
                ExampleClass().raise_base_exception()
            except BaseException: # pylint: disable=broad-exception-caught
                pass
        assert check_call_return_stack_order(r.events), "Unbalanced call stack"


def check_call_return_stack_order(events):
    stack = []
    for e in events:
        if e.event == "call":
            stack.append(e)
        elif e.event == "return":
            if len(stack) > 0:
                call = stack.pop()
                if call.id != e.parent_id:
                    return False
            else:
                return False
    if len(stack) == 0:
        return True

    return False
