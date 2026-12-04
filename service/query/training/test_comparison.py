import unittest
from datetime import datetime
from unittest.mock import AsyncMock,patch
from .comparison import previous_week
from .client import TrainingError
from .summary import TZ

class ComparisonTests(unittest.IsolatedAsyncioTestCase):
    async def test_adjacent_week_same_scope_and_deduplicated_activity(self):
        current={'start':'2026-11-23T00:00:00+08:00','category_id':'nationwide'}
        row={'activity':{'id':'shared','createdAt':'2026-11-16 10:00:00','startTime':'2026-11-16 10:00:00','endTime':'2026-11-22 20:00:00','name':'培训'},'users':[{'userId':'u','name':'人员','isCompletion':False}],'no_learners':False}
        result={'start':'2026-11-16T00:00:00+08:00','end_exclusive':current['start'],'activities':[row]}
        request=AsyncMock(return_value=result)
        departments=[{'scope':{'category_id':c},'plans':[]} for c in ('1','2')]
        with patch('service.query.training.comparison.collect',request):
            comparison=await previous_week(current,departments)
        self.assertTrue(comparison['available'])
        self.assertEqual(comparison['overview']['activities'],1)
        self.assertEqual(comparison['overview']['pending'],1)
        for call in request.await_args_list:
            self.assertEqual(call.args[1],datetime(2026,11,16,tzinfo=TZ))
            self.assertEqual(call.args[2],datetime(2026,11,23,tzinfo=TZ))

    async def test_missing_previous_week_is_not_zero(self):
        with patch('service.query.training.comparison.collect',AsyncMock(side_effect=TrainingError('接口失败'))):
            result=await previous_week({'start':'2026-11-23T00:00:00+08:00','category_id':'nationwide'},[{'scope':{'category_id':'1'},'plans':[]}])
        self.assertFalse(result['available'])
        self.assertNotIn('overview',result)
