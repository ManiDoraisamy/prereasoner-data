"""The browser release gate must not invent a second gold definition."""
from tests.test_datasets import grade_answer
from regress.browser_gold import grade as grade_browser_case


def main():
    scalar=lambda x, realization=None: {
        'result':{'columns':['amount'],'rows':[[x]]},
        **({'currency':{'status':'satisfied','realization':realization}} if realization else {}),
    }
    assert grade_answer(scalar('1509.36'),1509.36) is None
    assert grade_answer(scalar('1509.365'),1509.36) is not None
    assert grade_answer(scalar('1509.365'),1509.36,followup=True) is None
    assert grade_answer(scalar(108,'converted'),100,fx=True) is None
    assert grade_answer(scalar(100,'currency_filter'),100,fx=True) is not None
    assert grade_answer(scalar(100),100,fx=True) is not None
    assert grade_answer(scalar(100,'identity'),100,fx=True) is None
    assert grade_answer(scalar(120),100,fx=True) is not None
    assert grade_answer(scalar('NaN'),100) is not None
    assert grade_answer(scalar('Infinity'),100) is not None
    assert grade_answer({'result':{'rows':[['A'],['B']]}}, [['A'],['B']]) is None
    assert grade_answer({'result':{'rows':[['B'],['A']]}}, [['A'],['B']]) is not None
    assert grade_answer({'clarify':True},None) is None
    assert grade_answer(scalar(0),None) is not None
    assert grade_answer({'result':{'columns':['amount'],'rows':[[3],[4]]}},3) is not None
    assert grade_answer({'result':{'columns':['customer','extra'],'rows':[['A',1]]}},
                        {'columns':['customer'],'rows':[['A']]}) is None
    # A table gold is checked by its values, whatever the answer names the column (owner, 2026-12-09): the own-data
    # path names a column the request's links reach as the request does ("hospital → country" for "country").
    assert grade_answer({'result':{'columns':['highest hospital → country', 'transfers'],'rows':[['United States', 12]]}},
                        {'columns':['country'],'rows':[['United States']]}) is None
    assert grade_answer({'result':{'columns':['country'],'rows':[['Canada']]}},
                        {'columns':['country'],'rows':[['United States']]}) is not None
    assert grade_answer({'result':{'columns':['country'],'rows':[['United States'],['Canada']]}},
                        {'columns':['country'],'rows':[['United States']]}) is not None
    fx_item = {
        'expected': 1925, 'fx': True, 'response': {
            'result': {'columns': ['total'], 'rows': [[1925]]},
            'currency': {'status': 'satisfied', 'realization': 'converted', 'target': 'GBP'},
            'assistant_reply': 'For all of Europe, your total is about £1,925 GBP.',
        },
    }
    assert grade_browser_case(fx_item)['passed'] is True
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'],
        'assistant_reply': 'For all of Europe, your total is about £810 GBP.',
    }})['passed']
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'], 'assistant_reply': 'For all of Europe, your total is $1,925 USD.',
    }})['passed']
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'], 'result': {'columns': ['total'], 'rows': [[2102]]},
        'currency': {'status': 'satisfied', 'realization': 'raw_sum', 'target': 'GBP'},
        'assistant_reply': 'For all of Europe, your total is about £2,102 GBP.',
    }})['passed']
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'], 'assistant_reply': 'I cannot convert this amount to GBP.',
    }})['passed']
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'],
        'assistant_reply': 'The earlier figure was £1,925 GBP, but the total is £810 GBP.',
    }})['passed']
    assert not grade_browser_case({**fx_item, 'response': {
        **fx_item['response'],
        'assistant_reply': 'The total is 1,925, expressed in GBP.',
    }})['passed']
    assert grade_browser_case({**fx_item, 'response': {
        **fx_item['response'],
        'assistant_reply': 'GBP total: 1,925.',
    }})['passed']
    # The chat writes a verified currency beside the amount, so a right value cannot fail on wording.
    # These are the replies the 2026-09-30 gate failed (formfacade-leads), as the chat now sends them.
    from orchestrator.orchestrator import _grounded_presentation
    converted = {
        'status': 'answered', 'answer': {'columns': ['total_usd'], 'rows': [[70401]]},
        'calculations': [{'specification': 'currency', 'status': 'satisfied',
                          'realization': 'converted', 'target': 'USD'}],
    }
    for prose in (
        'In US dollars, your total budget for the European entries comes to 70,401.',
        'For all of Europe, your total budget comes to 70,401 in US dollars.',
        'Your total comes to **$70,401.00**.',
        'That is **70,401** USD.',
    ):
        sent = _grounded_presentation(converted, prose)
        assert grade_browser_case({'expected': 70401, 'fx': True, 'response': {
            'result': converted['answer'], 'assistant_reply': sent,
            'currency': {'status': 'satisfied', 'realization': 'converted', 'target': 'USD'},
        }})['passed'] is True, (prose, sent)
    gate_manifest_holds_every_follow_up()
    print('dataset gold: 30 checks passed; the gate manifest holds every follow-up')


def gate_manifest_holds_every_follow_up():
    """The Chrome gate drives `regress.browser_gold.manifest()`. It folded a follow-up into an earlier question by its
    text, so the four eval.txt lines that ask their dataset's prompt again (assets, procurement, bank marketing,
    supplier report) were never asked (the 2026-12-15 review: 78 of 81). The class: a follow-up repeating the prompt,
    an earlier follow-up, the added rewrite question, or a line of the other kind (`chat:` or not)."""
    import tempfile
    from pathlib import Path
    from unittest.mock import patch
    import regress.browser_gold as gold
    from tests.test_datasets import DATASET_DIR, _eval_cases

    def follow_ups(manifest):
        return {item['dataset']: [(case['question'], case.get('chat', False)) for case in item['cases'][1:]]
                for item in manifest}

    shipped = follow_ups(gold.manifest())
    for name, cases in shipped.items():
        want = [(question, False) for question, _ in gold.REWRITE_EXPECTATIONS.get(name, [])]
        want += [(question, chat) for question, _, _, chat in _eval_cases(DATASET_DIR / name) or []]
        assert cases == want, (name, cases, want)
    lines = sum(len(_eval_cases(DATASET_DIR / name) or []) for name in shipped)
    chat = sum(chat for name in shipped for _, _, _, chat in _eval_cases(DATASET_DIR / name) or [])
    assert (lines, chat) == (81, 14), (lines, chat)
    for name in ('eval-formesign-assets-xls', 'eval-formesign-procurement-xlsx', 'eval-formfacade-bank-marketing',
                 'eval-neartail-supplier-report-xlsx'):
        prompt = (DATASET_DIR / name / 'prompt.txt').read_text(encoding='utf-8').strip()
        assert (prompt, False) in shipped[name], name

    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        (root / 'dataset.txt').write_text('made: a made dataset\n', encoding='utf-8')
        (root / 'eval.txt').write_text('', encoding='utf-8')
        made = root / 'made'
        made.mkdir()
        (made / 'prompt.txt').write_text('How many rows?\n', encoding='utf-8')
        (made / 'eval.txt').write_text('\n'.join([
            'How many rows? => 3',                  # the prompt again
            'What is the total? => 10',
            'What is the total? => 10',             # an earlier follow-up again
            'How many rows are there? => 3',        # the added rewrite question
            'chat: What is the total? => 10',       # an earlier line, the other kind
            'chat: and for B? => 4',
            'chat: and for B? => 4',
        ]) + '\n', encoding='utf-8')
        with patch.object(gold, 'DATASET_DIR', root), patch.object(gold, 'EXAMPLE_MANIFEST', root / 'dataset.txt'), \
                patch.object(gold, 'EVAL_MANIFEST', root / 'eval.txt'), patch.dict(gold.EXPECTED, {'made': ('own', 3)}), \
                patch.dict(gold.REWRITE_EXPECTATIONS, {'made': [('How many rows are there?', 3)]}):
            got = follow_ups(gold.manifest())['made']
        assert got == [('How many rows are there?', False), ('How many rows?', False), ('What is the total?', False),
                       ('What is the total?', False), ('How many rows are there?', False), ('What is the total?', True),
                       ('and for B?', True), ('and for B?', True)], got


if __name__=='__main__':
    main()
