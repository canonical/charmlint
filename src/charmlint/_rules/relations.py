"""Relation rules — output a charm writes where other charms or its workload read it.

No rules here yet: the unordered-iteration rule this module first held
moved to ``correctness.py`` (CORRECTNESS-010) when relation-data writes
were dropped from it, since what it checks is not specific to relations.
"""
