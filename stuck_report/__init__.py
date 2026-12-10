"""Stuck-candidate reports for hiring managers.

Pipeline: normalize (CSV -> Records) -> dedupe (Records -> Applications)
-> rules (Applications -> StuckResults) -> report (per-manager grouping)
-> render (HTML).
"""
