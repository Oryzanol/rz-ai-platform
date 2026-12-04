"""Compare adjacent full training weeks under identical selection and scope rules."""
import asyncio
from datetime import datetime, timedelta
from .summary import collect, TZ
from .analysis import analyze
from .client import TrainingError


async def previous_week(current, departments):
    end = datetime.fromisoformat(current['start'])
    start = end - timedelta(days=7)
    gate = asyncio.Semaphore(3)
    async def department(d):
        async with gate:
            return await collect(d['scope']['category_id'], start, end, plans=d['plans'])
    try:
        snapshots = await asyncio.gather(*(department(d) for d in departments))
        rows = {r['activity']['id']: r for s in snapshots for r in s['activities']}
        snapshot = dict(category_id=current['category_id'],start=start.isoformat(),end_exclusive=end.isoformat(),
                        snapshot_at=datetime.now(TZ).isoformat(),activities=list(rows.values()),
                        excluded_activities=list({r['activity']['id']:r for s in snapshots for r in s.get('excluded_activities',[])}.values()))
        return {'available':True,'snapshot':snapshot,'overview':analyze(snapshot)['overview']}
    except TrainingError as e:
        return {'available':False,'start':start.isoformat(),'end_exclusive':end.isoformat(),'reason':str(e)}
