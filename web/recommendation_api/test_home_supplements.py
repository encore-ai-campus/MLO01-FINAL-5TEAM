"""The API must not look up a supplemental winner in the ranking catalog."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


class HomeSupplements(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import test_recommendation_input_parity as parity
        from home_exploration import load_product_windows
        self.load = load_product_windows
        _, _, self.rows, self.snapshot = parity.RecommendationInputParityTests().fixture(
            user='fixture-user', purchases=True)
        clock = self.snapshot['feature_read_at']
        self.snapshot.update(replay_run_id='demo', replay_at=clock, page='home')
        self.bundle = parity.fixture_bundle(parity.CapturedPredictor())
        self.at = int(clock.timestamp())
        self.product = dict(product_id=999, listed_at=self.at-100, published_at=self.at-90,
                            observed_at=self.at-50, active=True, category='category-2',
                            brand='brand-2', price=12.5, as_of=self.at-30, buyers_7d=3)
        self.window = dict(run='demo', available_at=self.at-10, valid_until=self.at+200,
                           products=[self.product])

    def windows(self, *items):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'list.json'
            path.write_text(json.dumps(list(items)), encoding='utf-8')
            return self.load(path)

    async def home(self, windows, counts, **overrides):
        with patch.object(Path, "read_bytes", return_value=b"fixture-token"):
            import main
        from online_ranking import rank_recommendations
        def run(request, deadline, rank, *args, **kwargs):
            return rank(*args)
        state = SimpleNamespace(home_product_windows=windows, relation_pool=None,
                                fallback_refresh=SimpleNamespace(read_object=None),
                                rank_executor=SimpleNamespace(run=AsyncMock(side_effect=run)))
        request = SimpleNamespace(app=SimpleNamespace(state=state), headers={'X-Home-Exploration': '1'},
                                  state=SimpleNamespace(request_id='check'))
        payload = dict(page='home', raw_session_id='fixture-browser')
        with patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED='1'), patch.object(
                main, 'read_neighbors_async', AsyncMock(return_value=self.rows)), patch.object(
                main, 'read_exploration_counts', AsyncMock(return_value=counts)), patch(
                'ml.rec_model.exploration.random.betavariate', side_effect=range(1, 300)) as draw:
            result = await main._personalized(
                request, self.bundle, payload, asyncio.get_running_loop().time()+5, None,
                read=AsyncMock(return_value={**self.snapshot, **overrides}),
                interests=lambda row: [], rank=rank_recommendations)
        return result, draw

    async def test_new_winner(self):
        base, _ = await self.home([], None)
        result, draw = await self.home(self.windows(self.window), {'500': [10, 2]})
        self.assertFalse(result['is_fallback'])
        self.assertEqual(base['items'][:9], result['items'][:9])
        last = result['items'][9]
        self.assertEqual((last['item_id'], last['category'], last['brand'], last['price']),
                         ('999', 'category-2', 'brand-2', 12.5))
        self.assertTrue(last['is_exploration'])
        self.assertEqual(draw.call_args.args, (2., 8.))
        self.assertNotIn(999, self.snapshot['catalog'])

    async def test_empty_and_missing_counts(self):
        windows = self.windows(self.window)
        result, _ = await self.home(windows, {})
        self.assertEqual(result['recommendations'][9], '999')
        base, _ = await self.home([], None)
        missing, draw = await self.home(windows, None)
        self.assertEqual(missing['items'], base['items'])
        draw.assert_not_called()

    async def test_wrong_time_run_or_inactive(self):
        for change in [dict(run='other'), dict(available_at=self.at+1), dict(valid_until=self.at),
                       dict(products=[dict(self.product, active=False)]),
                       dict(products=[dict(self.product, as_of=self.at+1)])]:
            result, _ = await self.home(self.windows(dict(self.window, **change)), {})
            self.assertNotIn('999', result['recommendations'])

    async def test_rewind_and_invalid_sources(self):
        from home_exploration import select_product_pool
        later = dict(self.window, available_at=self.at+200, valid_until=self.at+300,
                     products=[dict(self.product, product_id=1000)])
        windows = self.windows(self.window, later)
        for at, expected in [(self.at+200, 1000), (self.at, 999)]:
            pool = select_product_pool(windows, 'demo', at)
            self.assertEqual(set(pool.products), {expected})
        self.assertFalse(self.windows(self.window, self.window))
        self.assertFalse(self.windows(dict(self.window, products=[self.product, self.product])))
        self.assertFalse(self.windows(dict(self.window, products=[dict(self.product, buyers_7d=True)])))
        for field in ('listed_at', 'published_at', 'observed_at', 'active'):
            row = self.product.copy()
            del row[field]
            self.assertFalse(self.windows(dict(self.window, products=[row])))
