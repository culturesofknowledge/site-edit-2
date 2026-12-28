import re
from dataclasses import dataclass

from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement

from core import fixtures, constant
from core.constant import REL_TYPE_COMMENT_AUTHOR, REL_TYPE_COMMENT_ADDRESSEE, REL_TYPE_COMMENT_DATE, \
    REL_TYPE_COMMENT_DESTINATION, REL_TYPE_COMMENT_ROUTE, REL_TYPE_COMMENT_ORIGIN, REL_TYPE_COMMENT_REFERS_TO, \
    REL_TYPE_CREATED, REL_TYPE_WAS_SENT_FROM, REL_TYPE_WAS_ADDRESSED_TO, \
    REL_TYPE_WAS_SENT_TO, REL_TYPE_IS_RELATED_TO
from core.fixtures import fixture_default_lookup_catalogue, res_dict_a, res_dict_b
from core.helper import test_serv, query_serv
from core.helper.test_serv import EmloSeleniumTestCase, FieldValTester, CommonSearchTests
from core.models import Iso639LanguageCode, CofkUnionResource, CofkUnionSubject, CofkUnionComment, \
    CofkUnionFavouriteLanguage
from location import fixtures as location_fixtures
from login.fixtures import create_test_user__a
from manifestation import fixtures as manif_fixtures
from manifestation.models import CofkUnionManifestation, CofkManifManifMap
from person import fixtures as person_fixtures
from work import fixtures as work_fixtures, work_serv, subqueries
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, TestCase, RequestFactory
from django.urls import reverse
from work.forms import CompactSearchFieldset, ExpandedSearchFieldset
from work.views import WorkSearchView
from work.work_serv import DisplayableWork
from work.models import CofkUnionWork, CofkUnionLanguageOfWork
from work.recref_adapter import WorkLocRecrefAdapter, WorkResourceRecrefAdapter, WorkCommentRecrefAdapter, \
    WorkPersonRecrefAdapter


def wait_jquery_ready(selenium):
    return selenium.execute_script('return jQuery.active == 0')


class WorkFormTests(EmloSeleniumTestCase):

    def get_id_by_url_pattern(self, re_pattern):
        iwork_id = re.findall(re_pattern, self.selenium.current_url)
        self.assertTrue(iwork_id)
        iwork_id = iwork_id[0]
        return iwork_id

    def test_switch_tab_without_save(self):
        org_size = CofkUnionWork.objects.count()

        def _assert_url_case(url_endswith):
            self.assertTrue(self.selenium.current_url.endswith(url_endswith))

            # should have not CofkUnionWork created after change tab
            self.assertEqual(CofkUnionWork.objects.count(), org_size)

        self.goto_vname('work:corr_form')
        _assert_url_case('/work/form/corr/')

        self.goto_vname('work:dates_form')
        _assert_url_case('/work/form/dates/')

        self.goto_vname('work:places_form')
        _assert_url_case('/work/form/places/')

        self.goto_vname('work:details_form')
        _assert_url_case('/work/form/details/')

    def save_work(self, work: CofkUnionWork):
        work.work_id = work_serv.create_work_id(work.iwork_id)
        work.update_current_user_timestamp('test_user')
        work.save()
        return work

    def test_corr__create(self):
        self.goto_vname('work:corr_form')

        # fill form
        self.find_element_by_css('#id_author_comment-0-comment').send_keys('xxxxxx')
        field_val_tester = FieldValTester(self, [
            ('authors_as_marked', 'akdjalksdj'),
            ('authors_inferred', 1),
            ('addressees_uncertain', 1),
        ])
        field_val_tester.fill()

        self.click_submit()

        # assert work object
        iwork_id = self.get_id_by_url_pattern(r'/work/form/corr/(\d+)')
        work = CofkUnionWork.objects.filter(iwork_id=iwork_id).first()
        self.assertIsNotNone(work)
        self.assertGreater(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_AUTHOR)
                           .count(), 0)
        field_val_tester.assert_all(work)

        # unchanged field
        self.assertEqual(work.authors_uncertain, 0)
        self.assertEqual(work.addressees_inferred, 0)
        self.assertEqual(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_ADDRESSEE)
                         .count(), 0)

    def test_corr__update(self):

        work = CofkUnionWork()
        work.authors_uncertain = 1
        work.authors_as_marked = 'xxxxxx'
        self.save_work(work)

        self.goto_vname('work:corr_form', iwork_id=work.iwork_id)

        authors_as_marked_ele = self.find_element_by_css('#id_authors_as_marked')

        # assert db data have be loaded
        self.assertEqual(
            authors_as_marked_ele.get_attribute('value'),
            work.authors_as_marked,
        )
        self.assertIsNone(self.find_element_by_css('#id_authors_inferred').get_attribute('checked'))
        self.assertIsNotNone(self.find_element_by_css('#id_authors_uncertain').get_attribute('checked'))

        # edit for and submit
        input_authors_as_marked = 'wwwwwww'
        authors_as_marked_ele.clear()
        authors_as_marked_ele.send_keys(input_authors_as_marked)

        self.click_submit()

        # assert db updated
        work.refresh_from_db()
        work.authors_as_marked = input_authors_as_marked

    def test_corr__recref(self):
        test_serv.create_empty_lookup_cat()
        work = test_serv.create_work_by_dict()

        test_serv.create_person_by_dict()
        form_url = self.get_url_by_viewname('work:corr_form', iwork_id=work.iwork_id)
        test_cases = [
            dict(recref_form_name='selected_author_id',
                 target_obj=work,
                 related_manager=work.cofkworkpersonmap_set,
                 expected_rel_type=constant.REL_TYPE_CREATED,
                 form_url=form_url, ),
            dict(recref_form_name='selected_addressee_id',
                 target_obj=work,
                 related_manager=work.cofkworkpersonmap_set,
                 expected_rel_type=constant.REL_TYPE_WAS_ADDRESSED_TO,
                 form_url=form_url, ),
            dict(recref_form_name='new_earlier_letter',
                 target_obj=work,
                 related_manager=work.work_to_set,
                 expected_rel_type=constant.REL_TYPE_WORK_IS_REPLY_TO,
                 form_url=form_url, ),
        ]
        test_serv.run_recref_test_by_test_cases(self, test_cases)

    def test_dates__create(self):
        self.goto_vname('work:dates_form')

        # fill form
        field_val_tester = FieldValTester(self, [
            ('date_of_work_as_marked', 'akdjalksdj'),
            ('date_of_work_std_day', 12),
            ('date_of_work_std_year', 2020),
            ('date_of_work_std_is_range', 1),
            ('date_of_work_uncertain', 1),
            ('date_of_work_std_month', 8),
        ])
        field_val_tester.fill()
        self.find_element_by_css('#id_date_comment-0-comment').send_keys('xxxxxx')

        self.click_submit()

        # assert work object
        iwork_id = self.get_id_by_url_pattern(r'/work/form/dates/(\d+)')
        work = CofkUnionWork.objects.filter(iwork_id=iwork_id).first()
        self.assertIsNotNone(work)
        self.assertGreater(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_DATE)
                           .count(), 0)
        field_val_tester.assert_all(work)

        # unchanged field
        self.assertEqual(work.date_of_work_inferred, 0)
        self.assertEqual(work.date_of_work_approx, 0)

    def test_places__create(self):
        self.goto_vname('work:places_form')
        field_val_tester = FieldValTester(self, [
            ('origin_as_marked', 'akdjalksdj'),
            ('origin_uncertain', 1),
        ])
        field_val_tester.fill()
        self.find_element_by_css('#id_destination_comment-0-comment').send_keys('xxxxxx')
        self.find_element_by_css('#id_route_comment-0-comment').send_keys('xxxxxx')

        self.click_submit()

        # assert work object
        iwork_id = self.get_id_by_url_pattern(r'/work/form/places/(\d+)')
        work = CofkUnionWork.objects.filter(iwork_id=iwork_id).first()
        self.assertIsNotNone(work)
        field_val_tester.assert_all(work)

        # assert comment
        self.assertGreater(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_DESTINATION)
                           .count(), 0)
        self.assertGreater(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_ROUTE)
                           .count(), 0)
        self.assertEqual(work.cofkworkcommentmap_set.count(), 2)

        # unchanged field
        self.assertEqual(work.destination_as_marked, '')
        self.assertEqual(work.origin_inferred, 0)
        self.assertEqual(work.destination_inferred, 0)
        self.assertEqual(work.destination_uncertain, 0)
        self.assertEqual(work.cofkworkcommentmap_set.filter(relationship_type=REL_TYPE_COMMENT_ORIGIN)
                         .count(), 0)

    def prepare_language_data(self):
        lang_list = [Iso639LanguageCode(**lang_dict)
                     for lang_dict in [fixtures.lang_dict_eng, fixtures.lang_dict_ara]]
        for lang in lang_list:
            lang.save()
            CofkUnionFavouriteLanguage(language_code=lang).save()

        return lang_list

    def select_languages(self, input_lang_list):
        self.js_click('.lang_div .sf-select')
        for lang in input_lang_list:
            js = f"""
            let input_ele = document.querySelector('.lang_div .sf-input');
            input_ele.value = '{lang}';
            $(input_ele).trigger('keyup'); 
            input_ele.dispatchEvent(new KeyboardEvent("keydown", {{key: "Enter", bubbles: true}}))
            """
            self.selenium.execute_script(js)

    def test_details__create(self):
        self.prepare_language_data()

        self.goto_vname('work:details_form')

        input_lang_list = {'English', 'Arabic'}
        field_val_tester = FieldValTester(self, [
            ('editors_notes', 'akdjalksdj'),
            ('incipit', 'aaa'),
            ('ps', 'kjs'),
            ('keywords', 'xxxx'),
        ])
        field_val_tester.fill()
        self.find_element_by_css('#id_people_comment-0-comment').send_keys('xxxxxx')

        # select language
        self.select_languages(input_lang_list)

        self.click_submit()

        # assert work object
        iwork_id = self.get_id_by_url_pattern(r'/work/form/details/(\d+)')
        work: CofkUnionWork = CofkUnionWork.objects.filter(iwork_id=iwork_id).first()
        self.assertIsNotNone(work)
        field_val_tester.assert_all(work)
        self.assertIsNotNone(next(work.person_comments, None))
        self.assertEqual(work.language_set.count(), 2)
        self.assertSetEqual(
            {l.language_code.language_name for l in work.language_set.iterator()},
            input_lang_list
        )

        # unchanged field
        self.assertEqual(work.accession_code, '')
        self.assertEqual(work.explicit, '')
        self.assertIsNone(next(work.general_comments, None))

    def test_manif__create(self):
        self.prepare_language_data()

        work = self.save_work(CofkUnionWork())
        input_lang_list = {'English', }

        self.goto_vname('work:manif_init', iwork_id=work.iwork_id)
        iwork_id = self.get_id_by_url_pattern(r'/work/form/manif/(\d+)')
        self.assertEqual(iwork_id and int(iwork_id), work.iwork_id)

        self.selenium.maximize_window()

        field_val_tester = FieldValTester(self, [
            ('manifestation_type', 'E'),
            ('printed_edition_details', 'xkxkx'),
            ('manifestation_creation_date_month', 4),
            ('manifestation_creation_date_approx', 1),
            ('accompaniments', 'asdjask'),
            ('routing_mark_stamp', 'ksksk'),
            ('endorsements', 'zzzz'),
            ('manifestation_is_translation', 1),
        ])
        field_val_tester.fill()

        self.select_languages(input_lang_list)

        self.click_submit()

        # assert work object
        manif_id = re.findall(r'/work/form/manif/(\d+)/([^/#]+)', self.selenium.current_url)
        self.assertTrue(manif_id)
        manif_id = manif_id[0][1]
        manif = CofkUnionManifestation.objects.filter(manifestation_id=manif_id).first()
        self.assertIsNotNone(manif)

        field_val_tester.assert_all(manif)
        self.assertSetEqual(
            {l.language_code.language_name for l in manif.language_set.iterator()},
            input_lang_list
        )

        # unchanged field
        self.assertEqual(manif.manifestation_excipit, '')
        self.assertEqual(manif.manifestation_incipit, '')
        self.assertEqual(manif.non_letter_enclosures, '')
        self.assertEqual(manif.manifestation_creation_date_inferred, 0)


def create_related_obj_by_obj_dict(work, obj, rel_type: str, recref_adapter):
    obj.save()
    recref_adapter(work).upsert_recref(
        rel_type, work, obj
    ).save()


def prepare_works_for_search(core_constant=None):
    fixture_default_lookup_catalogue()
    works = []
    for w in [
        work_fixtures.work_dict_a,
        work_fixtures.work_dict_b,
    ]:
        works.append(work_fixtures.fixture_work_by_dict(w))

    target_work = works[0]
    # recref_serv.upsert_recref()

    #  person relationship
    create_related_obj_by_obj_dict(target_work,
                                   person_fixtures.create_person_obj_by_dict(person_fixtures.person_dict_a),
                                   REL_TYPE_CREATED, WorkPersonRecrefAdapter)
    create_related_obj_by_obj_dict(target_work,
                                   person_fixtures.create_person_obj_by_dict(person_fixtures.person_dict_b),
                                   REL_TYPE_WAS_ADDRESSED_TO, WorkPersonRecrefAdapter)

    # location relationship
    create_related_obj_by_obj_dict(target_work,
                                   location_fixtures.create_location_obj_by_dict(location_fixtures.location_dict_a),
                                   REL_TYPE_WAS_SENT_FROM, WorkLocRecrefAdapter)
    create_related_obj_by_obj_dict(target_work,
                                   location_fixtures.create_location_obj_by_dict(location_fixtures.location_dict_b),
                                   REL_TYPE_WAS_SENT_TO, WorkLocRecrefAdapter)

    manif_a = manif_fixtures.create_manif_obj_by_dict(manif_fixtures.manif_dict_a)
    manif_a.work = target_work
    manif_a.save()

    # resource relationship
    for res_dict in [res_dict_a, res_dict_b]:
        create_related_obj_by_obj_dict(target_work,
                                       CofkUnionResource(**res_dict),
                                       REL_TYPE_IS_RELATED_TO, WorkResourceRecrefAdapter)

    # subject relationship
    subject = CofkUnionSubject(subject_id=19191,
                               subject_desc='Astronomy')
    subject.save()
    target_work.subjects.add(subject)
    target_work.save()

    # comment relationship
    for comment in ['comment a', 'comment b']:
        create_related_obj_by_obj_dict(target_work,
                                       CofkUnionComment(comment=comment),
                                       REL_TYPE_COMMENT_REFERS_TO, WorkCommentRecrefAdapter)

    # language relationship
    lang_en = Iso639LanguageCode(code_639_3='eng',
                                 code_639_1='en',
                                 language_name='English', )
    lang_en.save()
    lang_jp = Iso639LanguageCode(code_639_3='jpn',
                                 code_639_1='jp',
                                 language_name='Japanese', )
    lang_jp.save()

    CofkUnionLanguageOfWork(work=target_work,
                            language_code=lang_en,
                            notes='notes a').save()
    CofkUnionLanguageOfWork(work=target_work,
                            language_code=lang_jp,
                            notes='notes b').save()

    return works


@dataclass
class ExpandedRow:
    editors_notes: str
    work_id: str
    date_for_ordering: str
    author_sender: str
    origin: str
    addressee: str
    destination: str
    uncertainties: str
    images: str
    manifestations: str
    related_resources: str
    subjects: str
    other_details: str
    last_edit: str
    id: str = ''


def assert_table_row(test_case, table_row, expected_data: dict):
    for k, v in expected_data.items():
        test_case.assertEqual(getattr(table_row, k), v)


class WorkSearchTests(EmloSeleniumTestCase, CommonSearchTests):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_common_search_test(self, 'work:search', prepare_works_for_search)

    def test_display_fields_in_list_view(self):
        table_type_id, data_type = 'display-as-list', ExpandedRow
        works = prepare_works_for_search()
        self.goto_search_page()
        self.find_search_btn().click()
        self.find_element_by_css(f'label[for={table_type_id}]').click()
        self.find_search_btn().click()

        for e in self.find_elements_by_css('#hidden_columns > span'):
            e.click()

        table_row_data_dict = dict()

        for row in self.find_elements_by_css('#results_table tr[entry_id]'):
            values = []
            for td in row.find_elements(By.CSS_SELECTOR, 'td'):
                values.append(td.text.strip())

            # row.get_dom_attribute()
            row: WebElement
            obj = data_type(*values)
            obj.id = int(row.get_attribute('entry_id'))
            table_row_data_dict[obj.id] = obj

        target_work = works[0]

        expected_data = dict(
            editors_notes=target_work.editors_notes,
            date_for_ordering='1122-11-22\n\nAs marked: work_dict_a.date_of_work_as_marked',
            author_sender='person aaaa, b. 1921',
            origin='location_name value\n\nAs marked: origin_as_marked value',
            addressee='person bbbb, d. 1922',
            destination='location_name value 2',
            uncertainties='',
            images='',
            manifestations='ABC. Postmark: postage_marks a. id_number_or_shelfmark a printed_edition_details a',
            related_resources='Resources:\nresource_name a\nresource_name b',
            subjects='Astronomy',
            other_details='Keywords: keywords value\n\nAbstract: abstract value\n\nLanguages: English (notes a), Japanese (notes b)\n\nNotes: comment a ~ comment b',
            id=target_work.iwork_id,
        )
        assert_table_row(self, table_row_data_dict[target_work.iwork_id], expected_data)

    def test_search_fields(self):
        """ should have no exception  """

        search_field_values = {
            'description': 'a',
            'date_of_work_as_marked': '1911',
            'date_of_work_std_year': '1911',
            'date_of_work_std_month': '1',
            'date_of_work_std_day': '2',
            'date_of_work_std_from': '1111',
            'date_of_work_std_to': '1112',
            'sender_or_recipient': 'a',
            'origin_or_destination': 'a',
            'creators_searchable': 'a',
            'notes_on_authors': 'a',
            'addressees_searchable': 'a',
            'places_from_searchable': 'a',
            'editors_notes': 'a',
            'places_to_searchable': 'a',
            'flags': 'a',
            'images': 'a',
            'manifestations_searchable': 'a',
            'related_resources': 'a',
            'language_of_work': 'a',
            'abstract': 'a',
            'general_notes': 'a',
            'original_catalogue': 'a',
            'accession_code': 'a',
            'mentioned_searchable': 'a',
            # 'origin_as_marked': 'a',
            'destination_as_marked': 'a',
            'subjects': 'a',
            'keywords': 'a',
            # 'drawer': 'a',
            'iwork_id': 'a',
            'change_timestamp_from': '1111',
            'change_timestamp_to': '1112',
        }

        table_type_id = 'display-as-list'
        prepare_works_for_search()
        self.goto_search_page()
        self.find_search_btn().click()
        self.find_element_by_css(f'label[for={table_type_id}]').click()

        for k, v in search_field_values.items():
            self.find_clear_search_btn().click()
            self.find_element_by_css(f'input[name={k}]').send_keys(v)
            self.find_search_btn().click()

    def test_flags_field_validation(self):
        fixture_default_lookup_catalogue()

        # Create test works with different flag combinations
        work_date_inferred = CofkUnionWork(work_id='flag_test_100', iwork_id=100, date_of_work_inferred=1)
        work_date_inferred.save()
        work_date_uncertain = CofkUnionWork(work_id='flag_test_101', iwork_id=101, date_of_work_uncertain=1)
        work_date_uncertain.save()
        work_date_approximate = CofkUnionWork(work_id='flag_test_102', iwork_id=102, date_of_work_approx=1)
        work_date_approximate.save()
        work_author_inferred = CofkUnionWork(work_id='flag_test_103', iwork_id=103, authors_inferred=1)
        work_author_inferred.save()
        work_author_uncertain = CofkUnionWork(work_id='flag_test_104', iwork_id=104, authors_uncertain=1)
        work_author_uncertain.save()
        work_addressee_inferred = CofkUnionWork(work_id='flag_test_105', iwork_id=105, addressees_inferred=1)
        work_addressee_inferred.save()
        work_addressee_uncertain = CofkUnionWork(work_id='flag_test_106', iwork_id=106, addressees_uncertain=1)
        work_addressee_uncertain.save()
        work_origin_inferred = CofkUnionWork(work_id='flag_test_107', iwork_id=107, origin_inferred=1)
        work_origin_inferred.save()
        work_origin_uncertain = CofkUnionWork(work_id='flag_test_108', iwork_id=108, origin_uncertain=1)
        work_origin_uncertain.save()
        work_destination_inferred = CofkUnionWork(work_id='flag_test_109', iwork_id=109, destination_inferred=1)
        work_destination_inferred.save()
        work_destination_uncertain = CofkUnionWork(work_id='flag_test_110', iwork_id=110, destination_uncertain=1)
        work_destination_uncertain.save()

        test_cases = [
            ("Date of work INFERRED", work_date_inferred),
            ("Date of work UNCERTAIN", work_date_uncertain),
            ("Date of work APPROXIMATE", work_date_approximate),
            ("Author/sender INFERRED", work_author_inferred),
            ("Author/sender UNCERTAIN", work_author_uncertain),
            ("Addressee/recipient INFERRED", work_addressee_inferred),
            ("Addressee/recipient UNCERTAIN", work_addressee_uncertain),
            ("Origin INFERRED", work_origin_inferred),
            ("Origin UNCERTAIN", work_origin_uncertain),
            ("Destination INFERRED", work_destination_inferred),
            ("Destination UNCERTAIN", work_destination_uncertain),
        ]

        self.goto_search_page()
        self.find_search_btn().click()  # Initial search to load the page

        for flag_string, expected_work in test_cases:
            with self.subTest(flag_string=flag_string):
                self.find_clear_search_btn().click()  # Clear previous search
                flags_input = self.find_element_by_css('input[name="flags"]')
                flags_input.send_keys(flag_string)
                self.find_search_btn().click()

                results = self.find_elements_by_css('#results_table tr[entry_id]')
                self.assertEqual(len(results), 1, f"Expected 1 result for '{flag_string}', got {len(results)}")
                self.assertEqual(int(results[0].get_attribute('entry_id')), expected_work.iwork_id)

        invalid_test_cases = [
            "Date INFERRED",
            "Author INFERRED",
            "Date APPROXIMATE",  # This was the original problematic case
            "Date of work INFERRED EXTRA",
            "Invalid Flag Combination",
            "Date of work INFERRED UNCERTAIN", # Should not match as a single phrase
        ]

        for flag_string in invalid_test_cases:
            with self.subTest(flag_string=flag_string):
                self.find_clear_search_btn().click()  # Clear previous search
                flags_input = self.find_element_by_css('input[name="flags"]')
                flags_input.send_keys(flag_string)
                self.find_search_btn().click()

                results = self.find_elements_by_css('#results_table tr[entry_id]')
                self.assertEqual(len(results), 0, f"Expected 0 results for invalid flag '{flag_string}', got {len(results)}")


class WorkFlagsTests(TestCase):
    """ flags() is the flags column of the CSV export, and should match old EMLO edit's format """

    def test_no_flags(self):
        self.assertEqual(work_serv.flags(CofkUnionWork()), '')

    def test_issue_example(self):
        # iwork_id 1008354 in emlo-project#855
        work = CofkUnionWork(date_of_work_inferred=1, date_of_work_uncertain=1, date_of_work_approx=1,
                             addressees_uncertain=1)

        self.assertEqual(work_serv.flags(work),
                         'Date of work INFERRED. Date of work UNCERTAIN. Date of work APPROXIMATE.'
                         ' ~ Addressee UNCERTAIN.')

    def test_date_approximate_only(self):
        self.assertEqual(work_serv.flags(CofkUnionWork(date_of_work_approx=1)), 'Date of work APPROXIMATE.')

    def test_all_groups_in_old_order_with_as_marked(self):
        work = CofkUnionWork(date_of_work_uncertain=1, date_of_work_as_marked='1 May',
                             authors_inferred=1, authors_as_marked='JL',
                             addressees_inferred=1,
                             origin_uncertain=1, origin_as_marked='Oxon',
                             destination_inferred=1, destination_uncertain=1)

        self.assertEqual(work_serv.flags(work),
                         'Date of work UNCERTAIN. (Date of work as marked: 1 May)'
                         ' ~ Author/sender INFERRED. (Author/sender as marked: JL)'
                         ' ~ Addressee INFERRED.'
                         ' ~ Origin UNCERTAIN. (Origin as marked: Oxon)'
                         ' ~ Destination INFERRED. Destination UNCERTAIN.')

    def test_as_marked_without_flag_is_left_out(self):
        self.assertEqual(work_serv.flags(CofkUnionWork(origin_as_marked='Oxon')), '')


class FormatWorkDateTests(SimpleTestCase):

    def test_full_date(self):
        self.assertEqual(work_serv._format_work_date(1666, 3, 5), '5 Mar 1666')

    def test_month_and_year(self):
        self.assertEqual(work_serv._format_work_date(1666, 3, None), 'Mar 1666')

    def test_year_only(self):
        self.assertEqual(work_serv._format_work_date(1666, None, None), '1666')

    def test_no_date(self):
        self.assertEqual(work_serv._format_work_date(None, None, None), 'Unknown date')

    def test_julian_leap_day_not_in_gregorian_calendar(self):
        # 1700 is a leap year in the Julian calendar but not the Gregorian one,
        # which datetime.date would reject
        self.assertEqual(work_serv._format_work_date(1700, 2, 29), '29 Feb 1700')

    def test_out_of_range_month_falls_back_to_year(self):
        self.assertEqual(work_serv._format_work_date(1666, 13, 1), '1666')


class WorkOverviewDateTests(TestCase):

    def setUp(self):
        self.client.force_login(create_test_user__a())

    def get_overview(self, work: CofkUnionWork):
        work.save()
        return self.client.get(reverse('work:overview_form', args=[work.iwork_id]))

    def test_undated_work_hides_placeholder_date(self):
        response = self.get_overview(CofkUnionWork(work_id='overview_undated', iwork_id=201))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, constant.DEFAULT_EMPTY_DATE_STR)
        self.assertNotContains(response, 'Date for ordering')

    def test_dated_work_shows_ordering_dates(self):
        response = self.get_overview(CofkUnionWork(work_id='overview_dated', iwork_id=202,
                                                   date_of_work_std='1650-03-01',
                                                   date_of_work_std_gregorian='1650-03-11'))

        self.assertContains(response, 'Date for ordering (in original calendar)')
        self.assertContains(response, '1650-03-01')
        self.assertContains(response, '1650-03-11')


class WorkOverviewMentionedFlagsTests(TestCase):
    """ emlo-project#883: inferred/uncertain flags of people and places mentioned appear in the overview tab """

    def setUp(self):
        self.client.force_login(create_test_user__a())

    def test_mentioned_flags(self):
        from location.models import CofkUnionLocation
        from work.models import CofkWorkLocationMap, CofkWorkPersonMap

        work = CofkUnionWork.objects.create(work_id='overview_mentioned_flags', iwork_id=203)
        person = person_fixtures.create_person_obj()
        person.foaf_name = 'Mentioned, Person'
        person.save()
        CofkWorkPersonMap.objects.create(work=work, person=person, relationship_type=constant.REL_TYPE_MENTION,
                                         person_mentioned_inferred=1, person_mentioned_uncertain=1)
        location = CofkUnionLocation.objects.create(location_name='Mentioned Place')
        CofkWorkLocationMap.objects.create(work=work, location=location,
                                           relationship_type=constant.REL_TYPE_MENTION_PLACE,
                                           place_mentioned_uncertain=1)

        response = self.client.get(reverse('work:overview_form', args=[work.iwork_id]))

        self.assertContains(response, '(INFERRED, UNCERTAIN)')
        self.assertContains(response, '(UNCERTAIN)')

    def test_no_flags(self):
        from work.models import CofkWorkPersonMap

        work = CofkUnionWork.objects.create(work_id='overview_mentioned_no_flags', iwork_id=204)
        person = person_fixtures.create_person_obj()
        person.save()
        CofkWorkPersonMap.objects.create(work=work, person=person, relationship_type=constant.REL_TYPE_MENTION)

        response = self.client.get(reverse('work:overview_form', args=[work.iwork_id]))

        self.assertContains(response, 'People mentioned:')
        self.assertNotContains(response, 'INFERRED')
        self.assertNotContains(response, 'UNCERTAIN')


class WorkSearchPrimaryNameTests(TestCase):
    """ emlo-project#873: starts/ends with on related people and places match the primary name """

    def setUp(self):
        from location.models import CofkUnionLocation
        from work.models import CofkWorkLocationMap, CofkWorkPersonMap

        self.work = CofkUnionWork.objects.create(work_id='work_primary_name', iwork_id=9951)
        person = person_fixtures.create_person_obj()
        person.foaf_name = 'Russis, Sigismundus'
        person.skos_altlabel = 'Rossi, Sigismondo'
        person.save()
        CofkWorkPersonMap.objects.create(work=self.work, person=person,
                                         relationship_type=constant.REL_TYPE_CREATED)
        location = CofkUnionLocation.objects.create(
            location_name="St John's College, University of Cambridge, Cambridge, Cambridgeshire, England",
            location_synonyms='Cambridge St Johns')
        CofkWorkLocationMap.objects.create(work=self.work, location=location,
                                           relationship_type=constant.REL_TYPE_WAS_SENT_FROM)

    def matches(self, lookup_fn_fn, lookup_key, value) -> bool:
        lookup_fn = query_serv.choices_lookup_map[lookup_key]
        q = lookup_fn_fn(lookup_fn, 'x', value,
                         [constant.REL_TYPE_CREATED, constant.REL_TYPE_WAS_SENT_FROM])
        return CofkUnionWork.objects.filter(q, pk=self.work.pk).exists()

    def test_person_starts_and_ends_with_primary_name_only(self):
        person_lookup = work_serv.lookup_person_searchable
        self.assertTrue(self.matches(person_lookup, 'starts_with', 'Russis'))
        self.assertFalse(self.matches(person_lookup, 'starts_with', 'Rossi'))  # synonym only
        self.assertTrue(self.matches(person_lookup, 'ends_with', 'Sigismundus'))
        self.assertFalse(self.matches(person_lookup, 'ends_with', 'Sigismondo'))
        self.assertTrue(self.matches(person_lookup, 'not_start_with', 'Rossi'))
        self.assertFalse(self.matches(person_lookup, 'not_start_with', 'Russis'))
        self.assertTrue(self.matches(person_lookup, 'equals', 'russis, sigismundus'))
        self.assertFalse(self.matches(person_lookup, 'equals', 'Russis'))
        self.assertFalse(self.matches(person_lookup, 'equals', 'Rossi, Sigismondo'))  # synonym only
        self.assertTrue(self.matches(person_lookup, 'not_equal_to', 'Russis'))
        # contains still searches synonyms
        self.assertTrue(self.matches(person_lookup, 'contains', 'Rossi'))

    def test_location_starts_and_ends_with_primary_name_only(self):
        location_lookup = work_serv.lookup_location_searchable
        self.assertFalse(self.matches(location_lookup, 'starts_with', 'Cambridge'))
        self.assertTrue(self.matches(location_lookup, 'starts_with', "St John's"))
        self.assertTrue(self.matches(location_lookup, 'ends_with', 'England'))
        self.assertFalse(self.matches(location_lookup, 'ends_with', 'Johns'))  # synonym only
        self.assertTrue(self.matches(location_lookup, 'equals',
                                     "St John's College, University of Cambridge, Cambridge, Cambridgeshire, England"))
        self.assertFalse(self.matches(location_lookup, 'equals', 'Cambridge'))
        self.assertTrue(self.matches(location_lookup, 'contains', 'Cambridge'))


class WorkSearchPaginationTests(TestCase):
    """
    A hand-edited ?num_record=<n> used to be passed straight through to
    ListView.paginate_by with no validation, so an arbitrarily large value
    (e.g. num_record=99999) forced the view to fetch and render every
    matching row in one page -- slow enough on a real dataset to time out
    the request. See BasicSearchView.get() / max_paginate_by.
    """

    def setUp(self):
        self.client.force_login(create_test_user__a())
        prepare_works_for_search()

    def test_num_record_is_capped_at_max_paginate_by(self):
        response = self.client.get('/work/search', {'num_record': 99999})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].per_page, 500)

    def test_valid_num_record_is_respected(self):
        response = self.client.get('/work/search', {'num_record': 50})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].per_page, 50)

    def test_non_numeric_num_record_falls_back_to_default(self):
        response = self.client.get('/work/search', {'num_record': 'not-a-number'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].per_page, 100)

    def test_non_positive_num_record_falls_back_to_default(self):
        response = self.client.get('/work/search', {'num_record': -5})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].per_page, 100)


class DisplayableWorkTests(TestCase):
    def test_date_for_ordering_with_default_empty_date(self):
        # Case 1: date_of_work_std is DEFAULT_EMPTY_DATE_STR
        work = CofkUnionWork(date_of_work_std=constant.DEFAULT_EMPTY_DATE_STR)
        displayable_work = DisplayableWork(work)
        self.assertEqual(displayable_work.date_for_ordering, constant.DEFAULT_EMPTY_DATE_STR)

        # Case 2: date_of_work_std is a normal date
        displayable_work = DisplayableWork(date_of_work_std='2023-01-15')
        self.assertEqual(displayable_work.date_for_ordering, '2023-01-15')

        # Case 3: date_of_work_std is empty (defaults to 9999-12-31), but year is set
        work = CofkUnionWork(date_of_work_std=None, date_of_work_std_year=2024,
                             date_of_work_std_month=2, date_of_work_std_day=29)
        displayable_work = DisplayableWork(work)
        self.assertEqual(displayable_work.date_for_ordering, constant.DEFAULT_EMPTY_DATE_STR)

        # Case 4: date_of_work_std is empty (defaults to 9999-12-31), year is set, month/day are default
        work = CofkUnionWork(date_of_work_std=None, date_of_work_std_year=2025) # Changed to None for consistency
        displayable_work = DisplayableWork(work)
        self.assertEqual(displayable_work.date_for_ordering, constant.DEFAULT_EMPTY_DATE_STR)

        # Case 5: date_of_work_std is None (defaults to 9999-12-31) and date_of_work_std_year is None
        work = CofkUnionWork(date_of_work_std=None, date_of_work_std_year=None)
        displayable_work = DisplayableWork(work)
        self.assertEqual(displayable_work.date_for_ordering, constant.DEFAULT_EMPTY_DATE_STR)


class WorkSearchToBeDeletedTests(TestCase):
    def setUp(self):
        fixture_default_lookup_catalogue()
        self.work_active = CofkUnionWork.objects.create(
            work_id='w_active_1',
            iwork_id=9001,
            description='test active',
            work_to_be_deleted=0,
        )
        self.work_deleted = CofkUnionWork.objects.create(
            work_id='w_deleted_1',
            iwork_id=9002,
            description='test deleted',
            work_to_be_deleted=1,
        )

    def test_form_choices(self):
        form = CompactSearchFieldset()
        self.assertIn('work_to_be_deleted', form.fields)
        choices = list(form.fields['work_to_be_deleted'].widget.choices)
        self.assertEqual(choices, [
            ('', 'Include works marked for deletion'),
            ('exclude', 'Exclude works marked for deletion'),
            ('only', 'Show only works marked for deletion'),
        ])

        expanded_form = ExpandedSearchFieldset()
        self.assertIn('work_to_be_deleted', expanded_form.fields)
        exp_choices = list(expanded_form.fields['work_to_be_deleted'].widget.choices)
        self.assertEqual(exp_choices, choices)

    def test_search_include_marked_for_deletion(self):
        rf = RequestFactory()
        req = rf.get('/work', {'description': 'test', 'description_lookup': 'contains'})
        req.user = AnonymousUser()
        view = WorkSearchView()
        view.setup(req)
        qs = view.get_queryset_by_request_data({'description': 'test', 'description_lookup': 'contains'})
        self.assertIn(self.work_active, qs)
        self.assertIn(self.work_deleted, qs)

        req_empty = rf.get('/work', {'work_to_be_deleted': ''})
        req_empty.user = AnonymousUser()
        view.setup(req_empty)
        qs_empty = view.get_queryset_by_request_data({'work_to_be_deleted': ''})
        self.assertIn(self.work_active, qs_empty)
        self.assertIn(self.work_deleted, qs_empty)

    def test_search_exclude_marked_for_deletion(self):
        rf = RequestFactory()
        req = rf.get('/work', {'work_to_be_deleted': 'exclude'})
        req.user = AnonymousUser()
        view = WorkSearchView()
        view.setup(req)
        qs = view.get_queryset_by_request_data({'work_to_be_deleted': 'exclude'})
        self.assertIn(self.work_active, qs)
        self.assertNotIn(self.work_deleted, qs)

    def test_search_only_marked_for_deletion(self):
        rf = RequestFactory()
        req = rf.get('/work', {'work_to_be_deleted': 'only'})
        req.user = AnonymousUser()
        view = WorkSearchView()
        view.setup(req)
        qs = view.get_queryset_by_request_data({'work_to_be_deleted': 'only'})
        self.assertNotIn(self.work_active, qs)
        self.assertIn(self.work_deleted, qs)

    def test_simplified_query(self):
        rf = RequestFactory()
        req = rf.get('/work', {'work_to_be_deleted': 'only'})
        req.user = AnonymousUser()
        view = WorkSearchView()
        view.setup(req)
        self.assertIn('Show only works marked for deletion', view.simplified_query)

        req = rf.get('/work', {'work_to_be_deleted': 'exclude'})
        req.user = AnonymousUser()
        view.setup(req)
        self.assertIn('Exclude works marked for deletion', view.simplified_query)

        req = rf.get('/work', {'work_to_be_deleted': ''})
        req.user = AnonymousUser()
        view.setup(req)
        self.assertNotIn('Show only works marked for deletion', view.simplified_query)
        self.assertNotIn('Exclude works marked for deletion', view.simplified_query)


class WorkSearchManifEnclosureTests(TestCase):
    """ The encloser is the `manif_to` and the enclosed letter is the `manif_from` of an 'enclosed_in' relationship """

    def setUp(self):
        self.work_encloser = CofkUnionWork.objects.create(work_id='w_encloser', iwork_id=9101)
        self.work_enclosed = CofkUnionWork.objects.create(work_id='w_enclosed', iwork_id=9102)
        self.work_unrelated = CofkUnionWork.objects.create(work_id='w_unrelated', iwork_id=9103)
        encloser = CofkUnionManifestation.objects.create(manifestation_id='m_encloser', work=self.work_encloser,
                                                         id_number_or_shelfmark='SM-OUTER')
        enclosed = CofkUnionManifestation.objects.create(manifestation_id='m_enclosed', work=self.work_enclosed,
                                                         id_number_or_shelfmark='SM-INNER')
        CofkUnionManifestation.objects.create(manifestation_id='m_unrelated', work=self.work_unrelated,
                                              id_number_or_shelfmark='SM-OTHER')
        CofkManifManifMap.objects.create(manif_from=enclosed, manif_to=encloser,
                                         relationship_type=constant.REL_TYPE_ENCLOSED_IN)

    def _search(self, value):
        condition = work_serv.lookup_manifestations_searchable(query_serv.choices_lookup_map['contains'],
                                                               'manifestations_searchable', value)
        return set(CofkUnionWork.objects.filter(condition))

    def test_had_enclosure(self):
        self.assertEqual(self._search('Had enclosure'), {self.work_encloser})

    def test_was_enclosed_in(self):
        self.assertEqual(self._search('Was enclosed in'), {self.work_enclosed})

    def test_label_with_shelfmark(self):
        self.assertEqual(self._search('Had enclosure: SM-INNER'), {self.work_encloser})
        self.assertEqual(self._search('Was enclosed in: SM-OUTER'), {self.work_enclosed})

    def test_label_with_own_shelfmark_does_not_match(self):
        self.assertEqual(self._search('Had enclosure: SM-OUTER'), set())
        self.assertEqual(self._search('Was enclosed in: SM-INNER'), set())

    def test_searchable_annotation_labels(self):
        works = CofkUnionWork.objects.annotate(manif_text=subqueries.create_joined_manif_ann_field())
        self.assertIn('Had enclosure: SM-INNER', works.get(pk=self.work_encloser.pk).manif_text)
        self.assertIn('Was enclosed in: SM-OUTER', works.get(pk=self.work_enclosed.pk).manif_text)


class WorkOverviewRelatedResourcesTests(TestCase):
    """ emlo-project#914: related resources appear under 'Further details and links' in the overview tab """

    def setUp(self):
        self.client.force_login(create_test_user__a())

    def test_related_resources(self):
        from core.models import CofkUnionResource
        from work.models import CofkWorkResourceMap

        work = CofkUnionWork.objects.create(work_id='overview_related_resources', iwork_id=205)
        for name, url, details in [('Manuscript image', 'http://example.com/img.pdf', 'Scan of page 1'),
                                   ('', 'http://example.com/no_name', '')]:
            resource = CofkUnionResource.objects.create(resource_name=name, resource_url=url,
                                                        resource_details=details)
            CofkWorkResourceMap.objects.create(work=work, resource=resource,
                                               relationship_type=constant.REL_TYPE_IS_RELATED_TO)

        response = self.client.get(reverse('work:overview_form', args=[work.iwork_id]))

        self.assertContains(response, 'Related resources:')
        self.assertContains(response, '<a href="http://example.com/img.pdf" target="_blank">Manuscript image</a>',
                            html=True)
        self.assertContains(response, 'Scan of page 1')
        self.assertContains(response, '<a href="http://example.com/no_name" target="_blank">'
                                      'http://example.com/no_name</a>', html=True)

    def test_no_related_resources(self):
        work = CofkUnionWork.objects.create(work_id='overview_no_related_resources', iwork_id=206)

        response = self.client.get(reverse('work:overview_form', args=[work.iwork_id]))

        self.assertNotContains(response, 'Related resources:')
