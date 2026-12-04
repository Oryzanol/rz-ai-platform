import unittest

from .analysis import analyze, phase, topic
from .summary import TZ, release_label
from datetime import datetime


def row(aid, name, results, *, end='2026-11-29 23:59:59', dept='部门A'):
    return {'activity': {'id': aid, 'name': name, 'createdAt': '2026-11-23 10:00:00',
                         'createUserId': 'creator', 'createUserName': '创建人',
                         'startTime': '2026-11-23 00:00:00', 'endTime': end},
            'users': [{'userId': uid, 'name': '同名人员', 'deptName': dept, 'isCompletion': status}
                      for uid, status in results], 'statistics_pages': [], 'no_learners': False}


def snapshot(rows):
    return {'activities': rows, 'snapshot_at': '2026-11-30T08:00:00+08:00',
            'start': '2026-11-23T00:00:00+08:00', 'end_exclusive': '2026-11-30T00:00:00+08:00'}


class AnalysisTests(unittest.TestCase):
    def test_user_confirmed_attempt_rule(self):
        self.assertEqual(release_label('A1培训（重考2）'), '补考')
        self.assertEqual(release_label('A1培训'), '首考')
        self.assertEqual(release_label('补考字样但没有指定关键字'), '补考')

    def test_weighted_pass_rate_unknowns_and_same_name_users(self):
        rows = [row('1', 'A1培训', [('a', True)]),
                row('2', 'A2培训', [('b', True), ('c', False), ('d', None)], dept='部门B')]
        a = analyze(snapshot(rows))
        self.assertEqual(a['overview']['passed'], 2)
        self.assertEqual(a['overview']['pending'], 1)
        self.assertEqual(a['overview']['unknown'], 1)
        self.assertEqual(a['overview']['people'], 4)
        self.assertEqual(a['overview']['pass_rate'], .5)  # not mean(100%, 33.33%)
        self.assertEqual(len(a['pending']), 1)
        self.assertEqual(len(a['unknown']), 1)

    def test_pending_followup_counts_same_user_per_training(self):
        rows = [row('1', 'A1培训', [('a', False)]),
                row('2', 'A1培训（重考1）', [('a', False), ('b', True)])]
        a = analyze(snapshot(rows))
        self.assertEqual(a['overview']['pending'], 2)
        self.assertEqual(a['overview']['overdue'], 2)
        self.assertEqual(a['overview']['pending_people'], 1)
        self.assertEqual(a['followup'][0]['pending'], 2)
        self.assertEqual(a['followup'][0]['overdue'], 2)
        self.assertEqual(a['pending'][0]['activity_id'], '1')
        self.assertIsNone(a['retake_history'])

    def test_unwatched_and_watched_pending_lists_are_separate(self):
        r = row('1', '培训', [('a', False), ('b', False), ('c', True)])
        r['users'][0].update(studyTime=0, studyNum=0, firstStudyTime=None)
        r['users'][1].update(studyTime=2, studyNum=1, firstStudyTime='2026-11-24 10:00:00')
        a = analyze(snapshot([r]))
        self.assertEqual(a['overview']['unwatched'], 1)
        group = a['exception_rows'][0]
        self.assertEqual(len(group['unwatched']), 1)
        self.assertEqual(len(group['unqualified']), 1)
        self.assertEqual(group['creator'], '创建人')

    def test_matching_keeps_department_and_week_and_handles_missing_original(self):
        self.assertEqual(topic('A1培训（48周） (重考2)'), topic('A1培训（48周）'))
        self.assertNotEqual(topic('A1培训（48周）'), topic('A2培训（48周）'))
        self.assertNotEqual(topic('A1培训（48周）'), topic('A1培训（47周）'))
        a = analyze(snapshot([row('1', 'A1培训（重考1）', [('a', True)])]))
        self.assertIsNone(a['retake_history'])
        self.assertEqual(a['by_type'][0]['pass_rate'], None)

    def test_invalid_training_does_not_enter_any_analysis(self):
        invalid = row('bad', '失效重考', [('a', False)])
        invalid.update(no_learners=True, source_message='计划没有包含任何学员')
        a = analyze(snapshot([invalid]))
        self.assertEqual(a['overview']['activities'], 0)
        self.assertEqual(a['overview']['total'], 0)
        self.assertEqual(a['overview']['pass_rate'], None)
        self.assertEqual(a['pending'], [])
        self.assertEqual(a['published'], [])

    def test_ongoing_pending_stays_in_overview_but_not_exception_list(self):
        a=analyze(snapshot([row('done','到期培训',[('a',False)]),row('ongoing','进行培训',[('b',False)],end='2026-12-06 23:59:59')]))
        self.assertEqual(a['overview']['pending'],2)
        self.assertEqual([r['activity'] for r in a['exception_rows']],['到期培训'])
        self.assertEqual(len(a['pending']),2)

    def test_phase_boundary_and_invalid_dates(self):
        p = row('1', '活动', [])['activity']
        self.assertEqual(phase(p, datetime(2026, 11, 29, 23, 59, 59, tzinfo=TZ)), '已到期')
        self.assertEqual(phase(p, datetime(2026, 11, 22, tzinfo=TZ)), '未开始')
        p['endTime'] = None
        self.assertEqual(phase(p, datetime(2026, 11, 30, tzinfo=TZ)), '时间缺失或异常')


if __name__ == '__main__':
    unittest.main()
