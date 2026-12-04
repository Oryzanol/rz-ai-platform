import unittest
from datetime import datetime

from .client import TrainingError, TrainingNoLearners
from .summary import TZ, collect, exclude_invalid, facts, release_label, reporting_week, window


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    def test_week_bounds_and_year_rollover(self):
        a, b = window(datetime(2026, 11, 30, 8, tzinfo=TZ))
        self.assertEqual((str(a.date()), str(b.date())), ('2026-11-23', '2026-11-30'))
        a, b = window(datetime(2027, 1, 4, tzinfo=TZ))
        self.assertEqual(str(a.date()), '2026-12-28')
        with self.assertRaises(ValueError):
            window(datetime(2026, 11, 30))

    async def test_full_scan_start_time_boundaries_and_all_people(self):
        a, b = window(datetime(2026, 11, 30, tzinfo=TZ))
        plans = [{'id': str(i), 'name': '培训', 'createdAt': value, 'startTime': value, 'endTime': '2026-12-06 23:59:59'}
                 for i, value in enumerate(['2026-11-23 00:00:00', '2026-11-29 23:59:59',
                                           '2026-11-30 00:00:00', '2026-11-22 23:59:59'])]
        calls = []
        async def request(path, params):
            calls.append((path, params.copy()))
            if path.endswith('/index'):
                page = params['page']
                return dict(total=4, size=100, page=page, planVoList=plans)
            pid = path.split('/')[-2]
            if pid == '1':
                raise TrainingNoLearners('计划没有包含任何学员')
            users = [{'userId': str(i), 'name': '同名', 'isCompletion': done}
                     for i, done in enumerate([True, False, None])]
            page = params['page']
            return dict(plan={'id': pid}, userStatisticsCount=3,
                        userStatisticsList=users[(page-1)*2:page*2], courseRecordList=[])
        data = await collect('category', a, b, request=request)
        self.assertEqual([r['activity']['id'] for r in data['activities']], ['0'])
        self.assertEqual([r['activity']['id'] for r in data['excluded_activities']], ['1'])
        self.assertEqual(len(data['activities'][0]['statistics_pages']), 2)
        self.assertEqual(facts(data), dict(activities=1, person_records=3, people=3,
                         learning_complete=1, learning_incomplete=1, learning_unknown=1, no_learners=0))
        self.assertEqual(release_label('培训（重考2）'), '补考')
        self.assertEqual(release_label('培训'), '首考')

    def test_exclusion_is_exact_idempotent_and_not_based_on_empty_list(self):
        rows = [dict(activity={'id': 'invalid'}, users=[], no_learners=True,
                     source_message='计划没有包含任何学员'),
                dict(activity={'id': 'valid-zero'}, users=[], no_learners=False),
                dict(activity={'id': 'other-error'}, users=[], no_learners=True,
                     source_message='其他状态，不推断失效')]
        source = {'activities': rows}
        filtered = exclude_invalid(source)
        self.assertEqual([r['activity']['id'] for r in filtered['activities']], ['valid-zero', 'other-error'])
        self.assertEqual(len(filtered['excluded_activities']), 1)
        self.assertEqual(exclude_invalid(filtered), filtered)
        self.assertEqual(len(source['activities']), 3)

    async def test_duplicate_list_or_missing_date_fail_closed(self):
        a, b = window(datetime(2026, 11, 30, tzinfo=TZ))
        for rows in ([{'id': 'same'}, {'id': 'same'}], [{'id': 'one', 'createdAt': 'bad'}]):
            async def request(path, params):
                return dict(total=len(rows), size=100, page=1, planVoList=rows)
            with self.assertRaises(TrainingError):
                await collect('category', a, b, request=request)

    async def test_repeated_person_page_fails(self):
        a, b = window(datetime(2026, 11, 30, tzinfo=TZ))
        async def request(path, params):
            if path.endswith('/index'):
                return dict(total=1, size=100, page=1, planVoList=[
                    {'id': '1', 'createdAt': '2026-11-24 00:00:00', 'startTime': '2026-11-24 00:00:00', 'endTime': '2026-11-29 00:00:00'}])
            return dict(plan={'id': '1'}, userStatisticsCount=2, userStatisticsList=[{'userId': 'same'}])
        with self.assertRaises(TrainingError):
            await collect('category', a, b, request=request)

    def test_week_includes_future_end_but_rejects_outside_start_and_is_idempotent(self):
        start, end = window(datetime(2026, 11, 30, tzinfo=TZ))
        def row(pid, began, ended):
            return dict(activity={'id': pid, 'createdAt': '2026-11-23 10:00:00', 'startTime': began, 'endTime': ended}, users=[], no_learners=False)
        data = {'start': start.isoformat(), 'end_exclusive': end.isoformat(), 'activities': [
            row('ok', '2026-11-23 00:00:00', '2026-11-29 23:59:59'),
            row('future', '2026-11-29 00:00:00', '2026-12-06 00:00:00'),
            row('boundary', '2026-11-23 00:00:00', '2026-11-30 00:00:00'),
            row('old', '2026-11-22 00:00:00', '2026-11-29 00:00:00')]}
        filtered = reporting_week(data)
        self.assertEqual([r['activity']['id'] for r in filtered['activities']], ['ok', 'future', 'boundary'])
        self.assertEqual(len(filtered['out_of_period_activities']), 1)
        self.assertEqual(reporting_week(filtered), filtered)

    def test_early_creation_and_future_end_do_not_exclude_start_week(self):
        start,end=window(datetime(2026,11,30,tzinfo=TZ))
        row={'activity':{'id':'early','createdAt':'2026-11-12 10:00:00','startTime':'2026-11-23 00:00:00','endTime':'2026-12-06 23:59:59'},'users':[],'no_learners':False}
        s=reporting_week({'start':start.isoformat(),'end_exclusive':end.isoformat(),'activities':[],'out_of_period_activities':[row]})
        self.assertEqual([r['activity']['id'] for r in s['activities']],['early'])
        self.assertEqual(s['out_of_period_activities'],[])
        self.assertEqual(s['selection_field'],'startTime')

    def test_report_metadata_keeps_other_families_unchanged(self):
        from service.scheduled_task import report_templates as t
        from service.scheduled_task.training_report import KEY
        self.assertTrue(t.is_preset_key(KEY))
        self.assertFalse(t.is_preset_key('training__other_scope__weekly'))
        self.assertEqual(t.period_of(KEY, datetime(2026, 11, 30, tzinfo=TZ)), ('2026-W48', '2026 第 48 周'))
        meta = t.preset_meta(KEY)
        self.assertEqual((meta['ticket_type'], meta['ticket_name'], meta['cron']), ('training', '培训统计', '0 6 * * 1'))
        self.assertEqual(t.preset_cron('change__nationwide__weekly'), '0 3 * * 1')


if __name__ == '__main__':
    unittest.main()
