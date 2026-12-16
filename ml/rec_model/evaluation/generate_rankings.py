"""Generate two rankings from one frozen request/candidate stream without fitting."""

import argparse
import importlib
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import numpy as np

from audit_2pct import recent_scores
from reco.core import Event, FEATURES, starts_new_session
from reco.pipeline import ranked_items
from ml.rec_model import hybrid_replay
from ml.rec_model.input_contract import require_closed
from ml.rec_model.inference import validate_serving_limits
from ml.rec_model.lineage import load_team_ranker
from ml.rec_model.price_policy import PriceState
from ml.rec_model.price_inputs.team_handoff import read_batches
from ml.rec_model.price_inputs.team_training import prepare_team_training_context
from .ranking_modes import RULES, HYBRID, check_pair, digest, read, read_frozen, require, utc


def ranking_pair(query, state, event, booster, expected, relation_version):
    """Create candidates once and vary only the ranking, using the serving functions."""
    features = query['features']
    items = query['items']
    require(len(items) == len(set(items)) <= 100 and features.shape == (len(items), len(FEATURES))
            and features.dtype == np.float32 and np.isfinite(features).all(), 'Invalid team candidate inputs')
    before = features.copy()
    rules = ranked_items(query, 'ranker', recent_scores(query), k=10)
    hybrid_replay.attach_context(state, event, query)
    hybrid = ranked_items(query, 'ranker', hybrid_replay.score_hybrid(booster, query), k=10)
    require(np.array_equal(before, query['features']), 'Ranking changed the candidate features')
    encoded = json.dumps([str(item) for item in items], separators=(',', ':')).encode()
    input_hash = sha256(encoded + b'\0' + before.astype('<f4', copy=False).tobytes(order='C')).hexdigest()
    shared = {**expected, 'candidate_ids':[str(item) for item in items],
              'retriever_version':relation_version, 'input_sha256':input_hash}
    return ({**shared, 'ranked_ids':[str(item) for item in rules], 'ranking_mode':RULES},
            {**shared, 'ranked_ids':[str(item) for item in hybrid], 'ranking_mode':HYBRID})


def ordered_events(connection, end, policy):
    """Read the frozen historical source; verify team session IDs again at selected requests."""
    previous = {}
    query = ('SELECT event_id,ts,row_no,source,user_id,item_id,action,category,brand,price,raw_session '
             'FROM events WHERE ts<? ORDER BY ts,source,row_no')
    for order, row in enumerate(connection.execute(query, (end,))):
        event = Event(*row, order=order)
        last = previous.get(event.user)
        event.session = (event.event_id if last is None or starts_new_session(
            last.ts, event.ts, policy['session_gap_seconds'], policy['session_gap_boundary']) else last.session)
        previous[event.user] = event
        yield event


def generate(frozen, model_folder, database, relation_json, interest_batches, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    manifest, requested = read_frozen(frozen)
    # Fixed outcomes supply the target; candidate reconstruction never reads these labels.
    selected = {row['request_id']:row for row in requested}
    require(all(isinstance(row.get('session_id'),str) and row['session_id'] for row in requested),
            'Frozen requests need their canonical session IDs')
    first_request = min(utc(row['request_time_utc']).timestamp() for row in requested)
    policy, booster, model = load_team_ranker(model_folder, first_request)
    identity = model['training_input']['team_sample']
    require(identity['version'] == manifest['sources']['sample']
            and identity['user_list_sha256'] == manifest['sources']['user_list_sha256'], 'Training sample differs')
    require(policy.get('ranking_mode') == RULES and policy.get('demo_ranking_mode') == HYBRID
            and policy.get('session_gap_boundary') == 'over', 'Ranking or session policy differs')
    validate_serving_limits(policy)
    require(policy['recommendation_limit'] == 10, '220 compares complete top-ten recommendations')
    require_closed(database)
    db_manifest = database.with_suffix('.manifest.json')
    record = read(db_manifest)
    index_sha = digest(database)
    require(record.get('complete') is True and record.get('event_db_sha256') == index_sha
            and manifest['sources'].get('index_sha256') == index_sha, 'Frozen event index differs')
    binding = record.get('common_sample', {})
    require(binding.get('version') == identity['version']
            and binding.get('user_list_sha256') == identity['user_list_sha256'], 'Event index sample differs')
    require(digest(relation_json) == manifest['relations']['source_json_sha256'], 'Frozen relation source differs')
    raw_relations = read(relation_json)
    relations = {int(key):value for key,value in raw_relations.items()}
    batches, batch_sha = read_batches(interest_batches)
    paths = {'frozen_manifest_sha256':frozen/'manifest.json', 'requests_sha256':frozen/'requests.jsonl',
             'event_db_sha256':database, 'event_manifest_sha256':db_manifest,
             'relation_sha256':relation_json, 'interest_batches_sha256':interest_batches,
             'training_report_sha256':model_folder/'price-model.json', 'model_sha256':model_folder/'ranker.txt',
             'policy_sha256':model_folder/'policy.json', 'training_requests_sha256':model_folder/'request-samples.json'}
    hashes = {key:digest(path) for key,path in paths.items()}
    code_paths = {name:Path(importlib.import_module(name).__file__) for name in (
        'ml.rec_model.evaluation.generate_rankings','ml.rec_model.hybrid_replay',
        'reco.pipeline','audit_2pct')}
    code_hashes = {name:digest(path) for name,path in code_paths.items()}
    require(hashes['interest_batches_sha256'] == batch_sha, 'Batch history changed before generation')
    state, history, outputs = PriceState(policy), defaultdict(list), {}
    users = {str(row['user']) for row in requested}
    end = utc(manifest['period_utc'][1]).timestamp()
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)) as connection:
        for event in ordered_events(connection,end,policy):
            state.observe(event)
            if str(event.user) in users:
                history[event.user].append(event)
            expected = selected.get(event.event_id)
            if expected is None:
                continue
            require(event.event_id not in outputs and event.action in (0,1)
                    and str(event.user) == expected['user'] and event.session == expected['session_id']
                    and event.ts == utc(expected['request_time_utc']).timestamp(), 'Request context differs from frozen input')
            _, query = prepare_team_training_context(state,history[event.user],event,relations,
                interest_batches=batches,browser_purchases=())
            outputs[event.event_id] = ranking_pair(query,state,event,booster,expected,
                                                   manifest['relations']['retriever_version'])
    require(outputs.keys() == selected.keys(), 'Missing frozen request in the event source')
    require_closed(database)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.ranking-generation-',dir=output.parent) as directory:
        staged = Path(directory)/'rankings'
        staged.mkdir()
        for position,name in enumerate(('rules.jsonl','hybrid.jsonl')):
            with (staged/name).open('x',encoding='utf-8',newline='\n') as stream:
                for expected in requested:
                    stream.write(json.dumps(outputs[expected['request_id']][position],ensure_ascii=False,allow_nan=False)+'\n')
        check_pair(requested,manifest,staged/'rules.jsonl',staged/'hybrid.jsonl')
        require(all(digest(path)==hashes[key] for key,path in paths.items()), 'Frozen inputs changed during generation')
        require(all(digest(path)==code_hashes[name] for name,path in code_paths.items()),
                'Ranking source changed during generation')
        proof = {**hashes, 'generation_sources_sha256':code_hashes, 'rules_sha256':digest(staged/'rules.jsonl'), 'hybrid_sha256':digest(staged/'hybrid.jsonl'),
                 'relations':manifest['relations'], 'input_code_version':model['input_code_version'],
                 'code_version':model['code_version'], 'scope':'local_same_candidate_ranking_generation',
                 'counts':manifest['counts'], 'team_api_validation':'unverified',
                 'historical_model_and_relation_availability':'unverified', 'browser_purchase_assumption':'empty',
                 'training_executed':False, 'deployment_changed':False}
        (staged/'comparison-evidence.json').write_text(json.dumps(proof,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staged.rename(output)
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('frozen','model-folder','events','relations','interest-batches','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    args = parser.parse_args()
    try:
        result=generate(args.frozen,args.model_folder,args.events,args.relations,args.interest_batches,args.output)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (OSError,ValueError,KeyError,TypeError) as error:
        parser.exit(1,f'{error}\n')


if __name__ == '__main__':
    main()
