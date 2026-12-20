from poxbot.features.earthquake.p2pquake import EEW, EVENT_ADAPTER, P2PQuakeManager


def test_eew_accepts_null_areas() -> None:
    event = EVENT_ADAPTER.validate_python(
        {
            '_id': 'test-event',
            'time': '2026-10-16T12:48:54+09:00',
            'code': 556,
            'issue': {
                'time': '2026-10-16T12:48:54+09:00',
                'eventId': 'test-event',
                'serial': '1',
            },
            'cancelled': False,
            'areas': None,
        },
    )

    assert isinstance(event, EEW)
    assert event.areas == []


def test_p2pquake_cache_uses_fifo_and_deduplicates() -> None:
    manager = P2PQuakeManager(cache_size=2)

    def create_event(event_id: str, second: int) -> EEW:
        timestamp = f'2026-10-16T12:48:{second:02d}+09:00'

        return EEW.model_validate(
            {
                '_id': event_id,
                'time': timestamp,
                'code': 556,
                'issue': {
                    'time': timestamp,
                    'eventId': event_id,
                    'serial': '1',
                },
                'cancelled': False,
                'areas': [],
            },
        )

    first = create_event('first', 1)
    second = create_event('second', 2)
    third = create_event('third', 3)

    assert manager._cache_event(first)
    assert manager._cache_event(second)

    assert not manager._cache_event(first)

    assert manager._cache_event(third)

    assert [event.id for event in manager.cached_events] == ['third', 'second']
