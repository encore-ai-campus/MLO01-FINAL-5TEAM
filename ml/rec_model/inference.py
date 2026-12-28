"""Rank an already-observed team request using its service and feature snapshots."""

from audit_2pct import recent_scores
from reco.core import generate
from reco.pipeline import ranked_items

from . import hybrid_replay
from .candidates.team_context import TeamCandidateState
from .candidates.team_prior_interest import TeamPriorInterest, supplement_team_prior_interest, validate_aggregate
from .price_policy import prior_visit_limit


def validate_serving_limits(policy):
    candidates = policy.get('candidate_limit')
    recommendations = policy.get('recommendation_limit')
    if (type(candidates) is not int or type(recommendations) is not int
            or not 1 <= candidates <= 100 or not 1 <= recommendations <= min(10, candidates)):
        raise ValueError('Serving requires at most 100 candidates and 10 recommendations')


def has_display_price(price):
    """Check the numeric catalog price already selected at the replay read time."""
    from math import isfinite

    return type(price) in (int, float) and price > 0 and isfinite(price)


def priced_items(ordered_ids, catalog):
    return [product for product in ordered_ids if has_display_price(catalog.get(product, {}).get('price'))]


def item_reason(sources):
    # Prefer the most direct observed source when an item entered by several paths.
    for source, reason in (
        ('session_interest', '이번 세션에서 관심을 보인 상품'),
        ('prior_visit_interest', '이전 세션에서 관심을 보인 상품'),
        ('cf', '최근 관심 상품과 함께 관심받은 상품'),
        ('purchase_popular', '최근 구매 인기 상품'),
        ('catalog_fallback', '추천 정보가 부족해 상품 목록에서 보충'),
    ):
        if source in sources:
            return reason
    raise ValueError('Recommended item has no recognized serving candidate source')


class _RequestRelationRows:
    """Capture the baseline lookup for the optional supplementation pass of this request."""

    def __init__(self, reader):
        self.reader = reader
        self.rows = {}

    def get_many(self, seeds):
        self.rows = self.reader.get_many(seeds)
        return self.rows


def request_team_candidates(state, event, neighbors, weights, *, prior_interest: TeamPriorInterest,
                            current_events, user_purchases, browser_purchases, feature_read_at=None):
    """Use the supplied prior-session counts as the only source for supplementation."""
    if not isinstance(prior_interest, TeamPriorInterest):
        raise ValueError('Team recommendation requires a prior session aggregate')
    if event.action not in (0, 1) and not (event.action == 2 and feature_read_at is not None):
        raise ValueError('Expected a view, cart, or home read after a purchase')
    read_at = event.ts if feature_read_at is None else feature_read_at
    validate_aggregate(event, prior_interest, read_at)
    state = TeamCandidateState(state, event, prior_interest, current_events, user_purchases, browser_purchases)
    limit = prior_visit_limit(state.c)
    clock = state.scoring_event
    if hasattr(neighbors, 'get_many'):
        captured = _RequestRelationRows(neighbors)
        baseline = generate(state, clock, captured, weights)
        rows = captured.rows
    else:
        rows = neighbors
        baseline = generate(state, clock, rows, weights)
    return supplement_team_prior_interest(state, clock, rows, weights, baseline, limit, prior_interest)


def _home_exploration_item(items, counts, pool, state, inputs):
    """Map slot 10 back to a ranked ID or a separately evidenced new product."""
    if len(items) < 10 or counts is None or (pool is None and len(items) == 10):
        return None, None
    try:
        from .exploration import home_exploration_item

        extras = {}
        options = {}
        if pool is not None:
            from .candidates.new_products import additions

            extras = additions(pool, state, inputs, items, include_display=True)
            options['prior_strength'] = pool.prior_strength
        candidates = [*items, *extras]
        ordered_ids = tuple(map(str, candidates))
        selected = home_exploration_item(ordered_ids, counts, slot=10, **options)
        if type(selected) is str and selected in ordered_ids[9:]:
            product = candidates[ordered_ids.index(selected, 9)]
            return product, extras.get(product)
    except Exception:
        # An unavailable optional rule must preserve the personalized ranking.
        import logging

        logging.getLogger(__name__).warning('home_exploration_rule_unavailable')
    return None, None


def _supplement_item(product, supplement):
    anchor, display = supplement
    item = {'item_id': product, 'rank': 10,
            'reason': '최근 관심 상품과 비슷한 신상품',
            'personalization_sources': ['product_metadata'],
            'related_product_ids': [anchor], 'is_exploration': True}
    if display is not None:
        item.update(category=display.category, brand=display.brand, price=display.price)
    return item


def _has_personal_source(query, product):
    sources = query['sources'][product]
    return ('session_interest' in sources or 'prior_visit_interest' in sources
            or any(row['contribution'] > 0 for row in query['evidence'][product]))


def _display_item(query, item, rank, personalized):
    evidence = sorted({row['item_id'] for row in query['evidence'][item]
                       if row['contribution'] > 0})
    sources = set(query['sources'][item]) & {'session_interest', 'prior_visit_interest'}
    if evidence:
        sources.add('cf')
    personal = sorted(sources)
    return {'item_id': item, 'rank': rank,
            'reason': item_reason(personal if personalized else query['sources'][item]),
            'personalization_sources': personal, 'related_product_ids': evidence}


def rank_team_request(state, event, relations, *, mode='rules', rec_model_version, ranker_version=None,
                      booster=None, personalized_only=False, inspect_display_order=None,
                      home_exploration_counts=None, **request_inputs):
    """Rank against one pinned relation reader and report the loaded versions."""
    if not isinstance(rec_model_version, str) or not rec_model_version.strip():
        raise ValueError('A pinned recommendation bundle version is required')
    if not isinstance(relations.version, str) or not relations.version.strip():
        raise ValueError('A pinned relation version is required')
    if mode not in ('rules', 'hybrid'):
        raise ValueError('Unknown recommendation ranking mode')
    if inspect_display_order is not None and (not personalized_only or not callable(inspect_display_order)):
        raise ValueError('Inspect only the personalized pre-price order')
    if mode == 'hybrid':
        field, ranking_mode = 'demo_ranking_mode', 'protected_interest_then_lightgbm'
    else:
        field, ranking_mode = 'ranking_mode', 'cart_recent_purchase_popularity'
    if state.c.get(field) != ranking_mode:
        raise ValueError(f'Policy {field} must be {ranking_mode!r} for ranking mode {mode!r}')
    if mode == 'hybrid' and (booster is None or not isinstance(ranker_version, str) or not ranker_version.strip()):
        raise ValueError('Hybrid ranking requires a loaded, versioned ranker')
    validate_serving_limits(state.c)
    pool = request_inputs.pop('home_new_products', None)
    query = request_team_candidates(state, event, relations, tuple(state.c['request_weights']), **request_inputs)
    if mode == 'hybrid':
        hybrid_replay.attach_context(state, event, query)
        scores = hybrid_replay.score_hybrid(booster, query)
    else:
        scores = recent_scores(query)
    # Screen eligibility is applied after ranking, without changing the input matrix.
    items = ranked_items(query, 'ranker', scores, k=len(query['items']))
    if personalized_only:
        # Use the pinned catalog, never the price of an earlier interest event.
        # Take the limit only after both filters so later personal candidates can fill gaps.
        if state.now > request_inputs['prior_interest'].as_of:
            raise ValueError('Catalog observation follows the replay read time')
        personal = [product for product in items if _has_personal_source(query, product)]
        items = priced_items(personal, state.metadata)
        if inspect_display_order is not None:
            # Local comparison only. Do not expose hidden candidates in the API response.
            inspect_display_order(tuple(personal))
    limit = state.c['recommendation_limit']
    explored = supplement = None
    if personalized_only and limit == 10:
        explored, supplement = _home_exploration_item(items, home_exploration_counts, pool, state, request_inputs)
    items = items[:limit]
    if explored is not None and supplement is None:
        items[9] = explored
    # Materialize sorted explanations only for the displayed products.
    result = {
        'rec_model_version': rec_model_version, 'retriever_version': relations.version,
        'ranker_version': ranker_version if mode == 'hybrid' else None,
        'ranking_mode': ranking_mode,
        'candidate_count': len(query['items']), 'feature_count': query['features'].shape[1],
        'recommendation_basis': 'personalized' if personalized_only else 'ranked',
        'items': [_display_item(query, item, rank, personalized_only)
                  for rank, item in enumerate(items, 1)],
    }
    if supplement is not None:
        result['items'][9] = _supplement_item(explored, supplement)
    elif explored is not None:
        result['items'][9]['is_exploration'] = True
    return result
