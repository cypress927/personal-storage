"""Select an independent HTTP scenario, or run all in isolated instances."""
import argparse

from support import instance


def run_scenarios(**checks):
    parser = argparse.ArgumentParser(description="默认逐项运行全部场景", allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    for name in checks:
        group.add_argument(f"--{name}-only", dest="scenario", action="store_const", const=name)
    selected = parser.parse_args().scenario
    for name in ([selected] if selected else checks):
        with instance(name) as binary:
            checks[name](binary)
