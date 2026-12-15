from datetime import datetime, timezone
from urllib.request import Request, urlopen
import json, re
INDEX = 'https://data.sec.gov/submissions/CIK0001050446.json'
PURCHASES = 'https://www.strategy.com/purchases'
FORMS = {'8-K', '8-K/A', '10-Q', '10-Q/A', '10-K', '10-K/A'}
START = '2026-12-07'
BASELINE = dict(
    accession='0001193125-26-488929', form='8-K', accepted='2026-12-07T13:00:16+00:00',
    url='https://www.sec.gov/Archives/edgar/data/{cik}/000119312526488929/mstr-20261207.htm',
    period_start='2026-11-30', period_end='2026-12-06', kind='trades', buys=500, sells=None,
    holdings=853000, funding='披露以 MSTR 普通股销售净收益中的 2,410 万美元购币。'
)


def moment(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Expected an official timestamp with a timezone')
    return parsed.astimezone(timezone.utc)


def filings(now,cik="1050446"):
    req = Request(INDEX.replace("1050446",cik), headers={'User-Agent': 'BTC cycle dashboard research research@localhost'})
    with urlopen(req, timeout=15) as response:
        recent = json.load(response)['filings']['recent']
    fields = ('accessionNumber', 'form', 'filingDate', 'acceptanceDateTime', 'primaryDocument')
    columns = [recent[name] for name in fields]
    if not all(isinstance(column, list) and len(column) == len(columns[0]) for column in columns):
        raise ValueError('Incomplete SEC submissions index')
    result = {}
    for accession, form, day, accepted, document in zip(*columns):
        if form not in FORMS or day < ('2026-12-01' if cik=='1849635' else START):
            continue
        timestamp = moment(accepted)
        if timestamp > now:
            continue
        if not re.fullmatch(r'\d{10}-\d{2}-\d{6}', accession) or not re.fullmatch(r'[\w.-]+\.html?', document):
            raise ValueError('Unexpected SEC filing identifier')
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
        result[accession] = dict(accession=accession, form=form, accepted=timestamp.isoformat(), url=url)
    if not result and cik=='1050446':
        raise ValueError('SEC index is missing the known starting filing')
    return result


