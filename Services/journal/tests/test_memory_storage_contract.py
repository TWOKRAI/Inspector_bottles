"""Хранилище в памяти проходит общий набор порта (задача 1.2, слепой RED).

Свойства порта — в ``storage_contract.py``; здесь только подключение памяти, флаги способностей,
которые у памяти свои, и состав самого порта (поправка 13: ``policy``, ``set_policy``).
"""

from __future__ import annotations

import pytest

from Services.journal.interfaces import IJournalStorage
from Services.journal.memory_storage import make

pytest.register_assert_rewrite("Services.journal.tests.storage_contract")

from Services.journal.tests.storage_contract import StorageContractSuite  # noqa: E402 — после переписи assert


class TestMemoryStorageContract(StorageContractSuite):
    def make_storage(self) -> IJournalStorage:
        return make({})

    def test_memory_capability_flags(self, storage):
        caps = storage.capabilities()
        flags = ("shared", "durable", "text", "data_filter", "count", "cap", "retention")
        assert {name: caps[name] for name in flags} == {
            "shared": False,
            "durable": False,
            "text": False,
            "data_filter": False,
            "count": False,
            "cap": True,
            "retention": True,
        }


class _WithoutPolicy:
    def write_batch(self, records):
        return len(records)

    def read(self, q):
        return {}

    def capabilities(self):
        return {}

    def purge(self, journal, *, older_than_ts=None, keep_last=None):
        return 0

    def close(self):
        return None


class _OnlyPolicyGetter(_WithoutPolicy):
    def policy(self):
        return {}


class _OnlyPolicySetter(_WithoutPolicy):
    def set_policy(self, policy, /):
        return None


class _FullPort(_OnlyPolicyGetter, _OnlyPolicySetter):
    pass


@pytest.mark.parametrize(
    "candidate, accepted",
    [(_FullPort, True), (_WithoutPolicy, False), (_OnlyPolicyGetter, False), (_OnlyPolicySetter, False)],
    ids=["full", "no_policy_members", "no_set_policy", "no_policy"],
)
def test_port_requires_policy_and_set_policy(candidate, accepted):
    assert isinstance(candidate(), IJournalStorage) is accepted
