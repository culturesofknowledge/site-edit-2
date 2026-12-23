from pathlib import Path

from django.test import TestCase

from cllib import path_utils
from core.constant import REL_TYPE_WORK_MATCHES, REL_TYPE_MENTION, REL_TYPE_MENTION_PLACE, REL_TYPE_CREATED
from core.export_data.excel_header_values import WorkExcelHeaderValues
from core.exporter import RelationshipFrontendCsv
from core.fixtures import fixture_default_lookup_catalogue
from core.helper.view_components import DownloadCsvHandler
from institution.models import CofkUnionInstitution
from institution.views import InstSearchView, InstCsvHeaderValues
from location.models import CofkUnionLocation
from location.views import LocationCsvHeaderValues, LocationSearchView
from person.models import CofkUnionPerson
from person.views import PersonSearchView, PersonCsvHeaderValues
from work.fixtures import fixture_work_simple_a
from work.models import CofkWorkWorkMap, CofkWorkPersonMap, CofkWorkLocationMap
from work.views import WorkSearchView, WorkCsvHeaderValues
from work.work_serv import DisplayableWork

# Column indices (0-based) of the "matched letters" pair in
# WorkExcelHeaderValues.get_header_list() - BD and BE respectively.
MATCH_IDS_COL = 55
MATCH_POSITION_COL = 56


class TestWorkExcelHeaderValues(TestCase):

    def test_obj_to_values(self):
        fixture_default_lookup_catalogue()
        hv = WorkExcelHeaderValues()
        work = DisplayableWork()
        work.save()
        values = hv.obj_to_values(work)

        self.assertGreater(len(values), 0)

    def test_obj_to_values_no_matches(self):
        """A letter with no match relationships at all has no match group to
        report, so both the IDs column (BD) and the position column (BE) are
        left blank."""
        fixture_default_lookup_catalogue()
        hv = WorkExcelHeaderValues()
        work = DisplayableWork(work_id='work_500728', iwork_id=500728)
        work.save()

        values = hv.obj_to_values(work)

        self.assertEqual(values[MATCH_IDS_COL], '')
        self.assertEqual(values[MATCH_POSITION_COL], '')

    def test_obj_to_values_matched_letters(self):
        """Matches column (BD) lists every letter ID in the group, including
        self, in ascending order; position column (BE) is self's 1-based
        position in that list - matching the reported ID 500728 example
        (31381; 400696; 500728 -> position 3)."""
        fixture_default_lookup_catalogue()

        work_31381 = DisplayableWork(work_id='work_31381', iwork_id=31381)
        work_31381.save()
        work_400696 = DisplayableWork(work_id='work_400696', iwork_id=400696)
        work_400696.save()
        work_500728 = DisplayableWork(work_id='work_500728', iwork_id=500728)
        work_500728.save()

        # Direct pairwise links from 500728, one in each direction, to
        # exercise both the forward and reverse halves of
        # find_matching_works_by_rel_type().
        CofkWorkWorkMap.objects.create(
            work_from=work_500728, work_to=work_31381,
            relationship_type=REL_TYPE_WORK_MATCHES,
            creation_user='test', change_user='test',
        )
        CofkWorkWorkMap.objects.create(
            work_from=work_400696, work_to=work_500728,
            relationship_type=REL_TYPE_WORK_MATCHES,
            creation_user='test', change_user='test',
        )

        hv = WorkExcelHeaderValues()
        values = hv.obj_to_values(work_500728)

        self.assertEqual(values[MATCH_IDS_COL], '31381; 400696; 500728')
        self.assertEqual(values[MATCH_POSITION_COL], 3)


class TestWorkCsvHeaderValues(TestCase):
    RELATED_RESOURCES_COL = WorkCsvHeaderValues().get_header_list().index('Related resources')

    def test_related_resources_includes_matching_letters(self):
        """Issue #849: matching letters must appear in the 'Related resources' column."""
        fixture_default_lookup_catalogue()
        work_a = DisplayableWork(work_id='work_31381', iwork_id=31381, description='letter a')
        work_a.save()
        work_b = DisplayableWork(work_id='work_400696', iwork_id=400696, description='letter b')
        work_b.save()
        work_c = DisplayableWork(work_id='work_500728', iwork_id=500728, description='letter c')
        work_c.save()
        CofkWorkWorkMap.objects.create(
            work_from=work_c, work_to=work_a,
            relationship_type=REL_TYPE_WORK_MATCHES,
            creation_user='test', change_user='test',
        )
        CofkWorkWorkMap.objects.create(
            work_from=work_b, work_to=work_c,
            relationship_type=REL_TYPE_WORK_MATCHES,
            creation_user='test', change_user='test',
        )

        values = list(WorkCsvHeaderValues().obj_to_values(work_c))

        self.assertEqual(
            values[self.RELATED_RESOURCES_COL],
            'Matches: [Letter ID: 31381] letter a ~ Matches: [Letter ID: 400696] letter b',
        )

    def test_related_resources_matching_letters_no_duplicates(self):
        """A match stored in both directions (A -> B and B -> A) is listed once,
        and a letter linked as matching itself is not listed."""
        fixture_default_lookup_catalogue()
        work_a = DisplayableWork(work_id='work_37359', iwork_id=37359, description='letter a')
        work_a.save()
        work_b = DisplayableWork(work_id='work_100893', iwork_id=100893, description='letter b')
        work_b.save()
        for work_from, work_to in [(work_a, work_b), (work_b, work_a), (work_a, work_a)]:
            CofkWorkWorkMap.objects.create(
                work_from=work_from, work_to=work_to,
                relationship_type=REL_TYPE_WORK_MATCHES,
                creation_user='test', change_user='test',
            )

        values = list(WorkCsvHeaderValues().obj_to_values(work_a))

        self.assertEqual(values[self.RELATED_RESOURCES_COL], 'Matches: [Letter ID: 100893] letter b')

    def test_related_resources_blank_without_relations(self):
        fixture_default_lookup_catalogue()
        work = DisplayableWork(work_id='work_1', iwork_id=1)
        work.save()
        values = list(WorkCsvHeaderValues().obj_to_values(work))
        self.assertEqual(values[self.RELATED_RESOURCES_COL], '')


class MockResolver:
    def __init__(self, app_name):
        self.app_name = app_name


class MockUser:
    is_authenticated = False
    pk = None


class MockRequest:
    def __init__(self, app_name):
        self.resolver_match = MockResolver(app_name)
        self.GET = {}
        self.user = MockUser()


class TestDownloadCsvHandler(TestCase):

    def assert_with_search_view(self, search_view, header_values, expected_len):
        file_path = path_utils.create_tmp_path(prefix='search_results_', suffix='.csv')
        csv_handler = DownloadCsvHandler(header_values)
        csv_handler.create_csv_file(search_view.get_queryset_by_request_data({}, sort_by=''), file_path)
        self.assertEqual(
            len(Path(file_path).read_text().splitlines()),
            expected_len
        )

    def test_person_csv(self):
        person = CofkUnionPerson(foaf_name='aa')
        person.save()
        self.assert_with_search_view(PersonSearchView(request=MockRequest('person')), PersonCsvHeaderValues(), 2)

    def test_work_csv(self):
        fixture_work_simple_a()
        fixture_default_lookup_catalogue()
        self.assert_with_search_view(WorkSearchView(request=MockRequest('work')), WorkCsvHeaderValues(), 2)

    def test_inst_csv(self):
        inst = CofkUnionInstitution(institution_name='aa')
        inst.save()
        self.assert_with_search_view(InstSearchView(request=MockRequest('repository')), InstCsvHeaderValues(), 2)

    def test_location_csv(self):
        location = CofkUnionLocation(location_name='aa')
        location.save()
        self.assert_with_search_view(LocationSearchView(request=MockRequest('location')), LocationCsvHeaderValues(), 2)


class TestMentionedFlagsExport(TestCase):
    """inferred / uncertain flags of people / places mentioned in the csv, excel and exporter output"""

    def setUp(self):
        fixture_default_lookup_catalogue()
        self.work = DisplayableWork(work_id='work_600001', iwork_id=600001)
        self.work.save()
        self.person_a = CofkUnionPerson.objects.create(person_id='person_a', foaf_name='Person A')
        self.person_b = CofkUnionPerson.objects.create(person_id='person_b', foaf_name='Person B')
        self.location_a = CofkUnionLocation.objects.create(location_name='Place A')
        self.location_b = CofkUnionLocation.objects.create(location_name='Place B')
        user_fields = dict(creation_user='test', change_user='test')
        self.person_map_a = CofkWorkPersonMap.objects.create(
            work=self.work, person=self.person_a, relationship_type=REL_TYPE_MENTION,
            person_mentioned_inferred=1, person_mentioned_uncertain=1, **user_fields)
        CofkWorkPersonMap.objects.create(
            work=self.work, person=self.person_b, relationship_type=REL_TYPE_MENTION, **user_fields)
        self.author_map = CofkWorkPersonMap.objects.create(
            work=self.work, person=self.person_b, relationship_type=REL_TYPE_CREATED, **user_fields)
        CofkWorkLocationMap.objects.create(
            work=self.work, location=self.location_a, relationship_type=REL_TYPE_MENTION_PLACE, **user_fields)
        self.location_map_b = CofkWorkLocationMap.objects.create(
            work=self.work, location=self.location_b, relationship_type=REL_TYPE_MENTION_PLACE,
            place_mentioned_uncertain=1, **user_fields)

    def _get_work(self):
        return DisplayableWork.objects.prefetch_related(
            'cofkworkpersonmap_set__person', 'cofkworklocationmap_set__location',
        ).get(pk=self.work.pk)

    @staticmethod
    def _to_value_dict(header_values, obj) -> dict:
        return dict(zip(header_values.get_header_list(), header_values.obj_to_values(obj)))

    def test_excel(self):
        values = self._to_value_dict(WorkExcelHeaderValues(), self._get_work())
        self.assertEqual(values['People mentioned'], 'Person A; Person B')
        self.assertEqual(values['EMLO IDs of people mentioned'],
                         f'{self.person_a.iperson_id}; {self.person_b.iperson_id}')
        self.assertEqual(values['People mentioned inferred (0=No; 1=Yes)'], '1; 0')
        self.assertEqual(values['People mentioned uncertain (0=No; 1=Yes)'], '1; 0')
        self.assertEqual(values['Places mentioned'], 'Place A; Place B')
        self.assertEqual(values['EMLO IDs of places mentioned'],
                         f'{self.location_a.location_id}; {self.location_b.location_id}')
        self.assertEqual(values['Places mentioned inferred (0=No; 1=Yes)'], '0; 0')
        self.assertEqual(values['Places mentioned uncertain (0=No; 1=Yes)'], '0; 1')

    def test_csv(self):
        values = self._to_value_dict(WorkCsvHeaderValues(), self._get_work())
        person_a, person_b = values['People mentioned'].split(' ~ ')
        self.assertTrue(person_a.startswith('Person A'))
        self.assertTrue(person_a.endswith(' (INFERRED, UNCERTAIN)'))
        self.assertTrue(person_b.startswith('Person B'))
        self.assertNotIn('INFERRED', person_b)
        self.assertNotIn('UNCERTAIN', person_b)
        self.assertEqual(values['Places mentioned'], 'Place A ~ Place B (UNCERTAIN)')

    def test_exporter_relationship(self):
        rel_csv = RelationshipFrontendCsv.__new__(RelationshipFrontendCsv)
        rel_csv.cache_published = {}

        def _values(recref):
            return self._to_value_dict(rel_csv, recref)

        values = _values(self.person_map_a)
        self.assertEqual((values['mentioned_inferred'], values['mentioned_uncertain']), (1, 1))
        values = _values(self.location_map_b)
        self.assertEqual((values['mentioned_inferred'], values['mentioned_uncertain']), (0, 1))
        values = _values(self.author_map)
        self.assertEqual((values['mentioned_inferred'], values['mentioned_uncertain']), (None, None))
