# Public datasets

The initial release contains one small, original synthetic OHLCV fixture.

| Dataset ID | File | Rows | Source | Use |
|---|---|---:|---|---|
| synthetic-ohlcv-001 | financial-research/synthetic-ohlcv-v1.csv | 12 | This repository's deterministic generator | Evaluator and tooling smoke tests |

The adjacent .manifest.json file records the dataset checksum, schema, seed, generation method, license, and limitations. Regenerate the fixture with:

    python scripts/generate_synthetic_ohlcv.py --rows 12 --seed 42

The sample is synthetic software test data. It is not exchange data, historical market data, or evidence of strategy performance. Never infer executable prices, liquidity, or profitability from it.
