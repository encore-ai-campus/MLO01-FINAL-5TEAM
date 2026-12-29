"""Offline Seoul budget for #430. See infra/docs/terraform/design.md."""

import argparse
import math

# Hours -> (NAT GB, average NLCU, S3 storage + writes + reads USD).
SCENARIOS = {
    70: ((2, 0.25, 0.0061 + 2.3093 + 0.1251), (10, 1, 0.0208 + 24.6289 + 1.9994)),
    105: ((3, 0.25, 0.0103 + 2.7711 + 0.1501), (15, 1, 0.0339 + 29.5537 + 2.3985)),
}
PRIVATE = 0.172 + 4 * 0.212 + 0.136 + 2 * 0.026 + 3 * 0.106
DISKS = 30 + 10 * 50 + 5


def estimate(hours, scenario, options: argparse.Namespace):
    nat_gb, nlcu, s3 = scenario
    runtime = 730 if options.network_month else hours
    bastion = not options.no_bastion
    disk_fraction = hours / 730 if options.short_ebs else 1
    return {
        "ec2": hours * (PRIVATE + bastion * 0.0117),
        "gp3": (DISKS + bastion * 30) * 0.0912 * disk_fraction,
        "ipv4": (runtime + bastion * hours) * 0.005,
        "nat": (runtime + nat_gb + options.extra_nat_gb) * 0.059,
        "nlb": runtime * 0.0225 + hours * nlcu * 0.006,
        "s3": s3,
        "extra": options.extra_usd,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--network-month", action="store_true", help="730h NAT, EIP and NLB"
    )
    disks = parser.add_mutually_exclusive_group()
    disks.add_argument(
        "--ebs-month",
        action="store_false",
        dest="short_ebs",
        help="keep all disks for a month instead of test hours only",
    )
    disks.add_argument("--short-ebs", action="store_true", help=argparse.SUPPRESS)
    parser.set_defaults(short_ebs=True)
    parser.add_argument("--no-bastion", action="store_true")
    parser.add_argument("--extra-nat-gb", type=float, default=0)
    parser.add_argument(
        "--extra-usd", type=float, default=0, help="pre-tax traffic and other charges"
    )
    args = parser.parse_args()
    if any(not math.isfinite(n) or n < 0 for n in (args.extra_nat_gb, args.extra_usd)):
        parser.error("additional usage and cost must be finite and nonnegative")
    for hours, cases in SCENARIOS.items():
        for label, case in zip(("low", "high"), cases, strict=True):
            costs = estimate(hours, case, args)
            total = round(sum(costs.values()) * 1.1, 2)
            items = " ".join(f"{key}={value:.4f}" for key, value in costs.items())
            print(
                f"{hours}h {label} {items} incl.VAT=${total:.2f} KRW={total * 1340:,.0f}"
            )


if __name__ == "__main__":
    main()
