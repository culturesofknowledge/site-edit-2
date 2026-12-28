import logging
import re
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.utils import timezone
from django_q.brokers import get_broker
from django_q.conf import Conf
from django_q.humanhash import uuid
from django_q.monitor import save_task

from audit.models import CofkUnionAuditLiteral
from core.constant import REL_TYPE_CREATED, REL_TYPE_COMMENT_REFERS_TO
from location.models import CofkUnionLocation
from person.models import CofkUnionPerson
from uploader.models import CofkCollectLocation, CofkCollectPerson, CofkCollectWork, CofkCollectWorkCorrection
from uploader.review import accept_works, accept_locations, accept_people, accept_corrections, \
    create_union_work
from uploader.spreadsheet import CofkUploadExcelFile
from uploader.test.test_serv import UploadIncludedFactoryTestCase, UploadIncludedTestCase, \
    spreadsheet_data, upload_status, MockMessages
from uploader.uploader_serv import DisplayableCollectWork
from uploader.views import upload_review
from work.models import CofkUnionWork
from work.work_serv import get_recref_display_name

log = logging.getLogger(__name__)


class TestAcceptLocations(UploadIncludedTestCase):

    def _make_collect_location(self, **kwargs):
        defaults = dict(
            upload=self.new_upload,
            location_id=1,
            location_name='London, England',
            element_1_eg_room='Room 3',
            element_2_eg_building='The Bell Inn',
            element_3_eg_parish='St George',
            element_4_eg_city='London',
            element_5_eg_county='Middlesex',
            element_6_eg_country='England',
            element_7_eg_empire='British Empire',
            location_synonyms='Londinium',
            editors_notes='capital city',
            latitude='51.5074',
            longitude='-0.1278',
        )
        defaults.update(kwargs)
        return CofkCollectLocation.objects.create(**defaults)

    def test_accept_locations_copies_all_fields(self):
        """accept_locations copies all fields from CofkCollectLocation to CofkUnionLocation."""
        self._make_collect_location()

        accept_locations(self.new_upload, username='admin')

        union_loc = CofkUnionLocation.objects.exclude(pk__in=[782, 400285]).get()
        self.assertEqual(union_loc.location_name, 'London, England')
        self.assertEqual(union_loc.element_1_eg_room, 'Room 3')
        self.assertEqual(union_loc.element_2_eg_building, 'The Bell Inn')
        self.assertEqual(union_loc.element_3_eg_parish, 'St George')
        self.assertEqual(union_loc.element_4_eg_city, 'London')
        self.assertEqual(union_loc.element_5_eg_county, 'Middlesex')
        self.assertEqual(union_loc.element_6_eg_country, 'England')
        self.assertEqual(union_loc.element_7_eg_empire, 'British Empire')
        self.assertEqual(union_loc.location_synonyms, 'Londinium')
        self.assertEqual(union_loc.editors_notes, 'capital city')
        self.assertEqual(union_loc.latitude, '51.5074')
        self.assertEqual(union_loc.longitude, '-0.1278')

    def test_accept_locations_links_collect_to_union(self):
        """accept_locations sets union_location FK on the collect record."""
        collect_loc = self._make_collect_location()

        accept_locations(self.new_upload, username='admin')

        collect_loc.refresh_from_db()
        self.assertIsNotNone(collect_loc.union_location)

    def test_accept_locations_name_only(self):
        """accept_locations works when only location_name is set (no element fields)."""
        CofkCollectLocation.objects.create(
            upload=self.new_upload, location_id=1, location_name='Rome',
        )

        accept_locations(self.new_upload, username='admin')

        union_loc = CofkUnionLocation.objects.exclude(pk__in=[782, 400285]).get()
        self.assertEqual(union_loc.location_name, 'Rome')


class TestAcceptPeople(UploadIncludedTestCase):

    def _make_collect_person(self, **kwargs):
        defaults = dict(
            upload=self.new_upload,
            iperson_id=9001,
            primary_name='Isaac Newton',
            gender='M',
            is_organisation='N',
            editors_notes='physicist',
            date_of_birth_year=1643,
            date_of_birth_month=1,
            date_of_birth_day=4,
            date_of_birth_inferred=1,
            date_of_birth_uncertain=0,
            date_of_birth_approx=0,
            date_of_birth_is_range=0,
            date_of_birth2_year=None,
            date_of_birth2_month=None,
            date_of_birth2_day=None,
            date_of_death_year=1727,
            date_of_death_month=3,
            date_of_death_day=31,
            date_of_death_inferred=0,
            date_of_death_uncertain=0,
            date_of_death_approx=0,
            date_of_death_is_range=0,
            date_of_death2_year=None,
            date_of_death2_month=None,
            date_of_death2_day=None,
        )
        defaults.update(kwargs)
        return CofkCollectPerson.objects.create(**defaults)

    def test_accept_people_copies_all_fields(self):
        """accept_people copies all fields from CofkCollectPerson to CofkUnionPerson."""
        self._make_collect_person()

        accept_people(self.new_upload, username='admin')

        union_person = CofkUnionPerson.objects.exclude(iperson_id__in=[15257, 885, 22859]).get()
        self.assertEqual(union_person.foaf_name, 'Isaac Newton')
        self.assertEqual(union_person.gender, 'M')
        self.assertEqual(union_person.is_organisation, 'N')
        self.assertEqual(union_person.editors_notes, 'physicist')
        self.assertEqual(union_person.date_of_birth_year, 1643)
        self.assertEqual(union_person.date_of_birth_month, 1)
        self.assertEqual(union_person.date_of_birth_day, 4)
        self.assertEqual(union_person.date_of_birth_inferred, 1)
        self.assertEqual(union_person.date_of_birth_uncertain, 0)
        self.assertEqual(union_person.date_of_birth_approx, 0)
        self.assertEqual(union_person.date_of_birth_is_range, 0)
        self.assertEqual(union_person.date_of_death_year, 1727)
        self.assertEqual(union_person.date_of_death_month, 3)
        self.assertEqual(union_person.date_of_death_day, 31)
        self.assertEqual(union_person.date_of_death_inferred, 0)
        self.assertEqual(union_person.date_of_death_uncertain, 0)
        self.assertEqual(union_person.date_of_death_approx, 0)
        self.assertEqual(union_person.date_of_death_is_range, 0)

    def test_accept_people_derives_precomputed_dates(self):
        """Regression test: date_of_birth/date_of_death/flourished have no
        matching field on CofkCollectPerson (only the granular year/month/day
        parts do), so they must be explicitly derived rather than left None."""
        from datetime import date
        self._make_collect_person(flourished_year=1670, flourished_month=5, flourished_day=2)

        accept_people(self.new_upload, username='admin')

        union_person = CofkUnionPerson.objects.exclude(iperson_id__in=[15257, 885, 22859]).get()
        self.assertEqual(union_person.date_of_birth, date(1643, 1, 4))
        self.assertEqual(union_person.date_of_death, date(1727, 3, 31))
        self.assertEqual(union_person.flourished, date(1670, 5, 2))

    def test_accept_people_copies_flourished_flags(self):
        # emlo-project#516
        self._make_collect_person(flourished_year=1650, flourished_inferred=1, flourished_uncertain=1,
                                  flourished_approx=1)

        accept_people(self.new_upload, username='admin')

        union_person = CofkUnionPerson.objects.exclude(iperson_id__in=[15257, 885, 22859]).get()
        self.assertEqual((union_person.flourished_inferred, union_person.flourished_uncertain,
                          union_person.flourished_approx), (1, 1, 1))

    def test_accept_people_links_collect_to_union(self):
        """accept_people sets union_iperson FK on the collect record."""
        collect_person = self._make_collect_person()

        accept_people(self.new_upload, username='admin')

        collect_person.refresh_from_db()
        self.assertIsNotNone(collect_person.union_iperson)

    def test_accept_people_roles_or_titles_copied_to_person_aliases(self):
        """accept_people copies free-text roles_or_titles onto person_aliases,
        the field the person-edit form labels 'Details of roles / titles'."""
        self._make_collect_person(roles_or_titles='Astronomer; correspondent of the Royal Society')

        accept_people(self.new_upload, username='admin')

        union_person = CofkUnionPerson.objects.exclude(iperson_id__in=[15257, 885, 22859]).get()
        self.assertEqual(union_person.person_aliases, 'Astronomer; correspondent of the Royal Society')

    def test_accept_people_name_only(self):
        """accept_people works when only primary_name is set."""
        CofkCollectPerson.objects.create(
            upload=self.new_upload, iperson_id=9001,
            primary_name='John Doe', gender='', is_organisation='',
        )

        accept_people(self.new_upload, username='admin')

        union_person = CofkUnionPerson.objects.exclude(iperson_id__in=[15257, 885, 22859]).get()
        self.assertEqual(union_person.foaf_name, 'John Doe')


class TestReview(UploadIncludedFactoryTestCase):

    def test_permission(self):
        # Create an instance of a GET request.
        request = self.factory.get("/upload")
        request.user = self.user

        self.assertRaises(PermissionDenied, upload_review, request, self.new_upload.upload_id)

    def test_admin_permission(self):
        # Create an instance of a GET request.
        request = self.factory.get("/upload")
        request.user = self.admin

        filename = self.create_excel_file(spreadsheet_data)

        cuef = CofkUploadExcelFile(self.new_upload, filename)

        response = upload_review(request, self.new_upload.upload_id)

        match = re.search(upload_status, str(response.content))

        self.assertEqual(cuef.errors, {})
        self.assertEqual(match.group('status'), 'Awaiting review')
        self.assertEqual(match.group('works'), '1')
        self.assertEqual(match.group('accepted'), '0')
        self.assertEqual(match.group('rejected'), '0')

    def test_accept_upload(self):
        filename = self.create_excel_file(spreadsheet_data)
        prefetch = ['authors', 'addressees', 'people_mentioned', 'languages', 'subjects', 'manifestations', 'resources',
                    'upload_status', 'addressees__iperson', 'authors__iperson', 'people_mentioned__iperson',
                    'manifestations__repository', 'authors__iperson__union_iperson',
                    'addressees__iperson__union_iperson', 'origin__location', 'destination__location',
                    'origin__location__union_location', 'destination__location__union_location',
                    'languages__language_code']
        cuef = CofkUploadExcelFile(self.new_upload, filename)

        works_paginator = Paginator(DisplayableCollectWork.objects.filter(upload=self.new_upload)
                                    .prefetch_related(*prefetch).order_by('pk'), 1000)

        context = { 'work_id': 'all', 'works_page': works_paginator.get_page(1), 'username': self.admin.username }

        accept_works(context, self.new_upload)
        name_of_first_author = next(CofkUnionWork.objects.first().find_persons_by_rel_type(REL_TYPE_CREATED)).foaf_name

        self.assertEqual(cuef.errors, {})
        self.assertEqual(self.new_upload.upload_status.status_id, 3)
        self.assertEqual(self.new_upload.total_works, 1)
        self.assertEqual(self.new_upload.works_accepted, 1)
        self.assertEqual(self.new_upload.works_rejected, 0)
        self.assertEqual(name_of_first_author, 'Newton')

        union_work = CofkUnionWork.objects.first()
        self.assertTrue(union_work.description)
        self.assertEqual(union_work.description, get_recref_display_name(union_work))

        # emlo-project#866: manifestation notes are kept, as a comment like in the manifestation form
        for manif in union_work.manif_set.all():
            self.assertEqual([c.comment for c in manif.find_comments_by_rel_type(REL_TYPE_COMMENT_REFERS_TO)],
                             ['test'])
            self.assertIsNotNone(manif.uuid)

    def test_reject_upload(self):
        filename = self.create_excel_file(spreadsheet_data)

        cuef = CofkUploadExcelFile(self.new_upload, filename)

        request = self.factory.post("/upload", {'work_id': 'all', 'action': 'reject', 'confirm': ''})
        request.user = self.admin
        request._messages = MockMessages()

        response = upload_review(request, self.new_upload.upload_id)

        match = re.search(upload_status, str(response.content))

        self.assertEqual(cuef.errors, {})
        self.assertEqual(match.group('status'), 'Review complete')
        self.assertEqual(match.group('works'), '1')
        self.assertEqual(match.group('accepted'), '0')
        self.assertEqual(match.group('rejected'), '1')


class TestReviewPagination(UploadIncludedFactoryTestCase):
    """
    A hand-edited ?per_page=<n> used to be passed straight through to
    Paginator with no validation, so an arbitrarily large value (e.g.
    per_page=99999) forced the review page to fetch every one of the
    upload's works -- with its 15-relation prefetch_related -- in one page.
    See _upload_review_works() / core.constant.MAX_UPLOAD_REVIEW_PER_PAGE.
    """

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.review_url = f'/upload/{self.new_upload.upload_id}/'

    def test_per_page_is_capped_at_max(self):
        response = self.client.get(self.review_url, {'per_page': 99999})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['works_page'].paginator.per_page, 5000)

    def test_valid_per_page_is_respected(self):
        response = self.client.get(self.review_url, {'per_page': 50})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['works_page'].paginator.per_page, 50)

    def test_non_numeric_per_page_falls_back_to_default(self):
        response = self.client.get(self.review_url, {'per_page': 'not-a-number'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['works_page'].paginator.per_page, 1000)

    def test_non_positive_per_page_falls_back_to_default(self):
        response = self.client.get(self.review_url, {'per_page': -5})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['works_page'].paginator.per_page, 1000)


class TestFailureEmails(UploadIncludedFactoryTestCase):
    """A failed upload is reported once it has run out of attempts (see Q_CLUSTER's max_attempts), a failed
    accept straight away as it isn't retried."""

    def _fail_task(self, hook, args, kwargs=None, attempts=Conf.MAX_ATTEMPTS, result='failed'):
        task_id, task_name = uuid()[1], uuid()[0]
        for _ in range(attempts):
            # sync stops save_task from closing the test's database connection
            save_task({'id': task_id, 'name': task_name, 'func': 'math.copysign', 'hook': hook, 'sync': True,
                       'args': args, 'kwargs': kwargs or {}, 'started': timezone.now(),
                       'stopped': timezone.now(), 'success': False, 'result': result},
                      get_broker())

    @patch('uploader.review.email_utils.send_email')
    def test_failed_accept_emails_reviewer_once(self, send_email):
        self._fail_task('uploader.review.notify_accept_failed', ({}, self.new_upload),
                        {'email_addresses': 'reviewer@example.com'}, attempts=1,
                        result='bad data : Traceback (most recent call last):')

        send_email.assert_called_once()
        self.assertEqual(send_email.call_args.args[0], 'reviewer@example.com')
        self.assertTrue(send_email.call_args.kwargs['content'].endswith('The error was: bad data'))

    @patch('core.helper.uploader_serv.email_utils.send_email')
    def test_failed_upload_emails_uploader_once(self, send_email):
        self._fail_task('core.helper.uploader_serv.notify_upload_failed',
                        (self.new_upload, True, 'letters.xlsx'))

        send_email.assert_called_once()
        self.assertEqual(send_email.call_args.args[0], 'test@user.com')
        self.assertIn('letters.xlsx', send_email.call_args.kwargs['content'])

    @patch('uploader.review.create_works', side_effect=ValueError('bad data'))
    def test_accept_works_raises_on_failure(self, _create_works):
        CofkCollectWork.objects.create(upload=self.new_upload, iwork_id=1, upload_status_id=1)
        works = Paginator(DisplayableCollectWork.objects.filter(upload=self.new_upload).order_by('pk'), 1000)
        context = {'work_id': 'all', 'works_page': works.get_page(1), 'username': self.admin.username}

        with self.assertRaises(ValueError):
            accept_works(context, self.new_upload)


class TestCreateUnionWork(UploadIncludedTestCase):

    def _make_collect_work(self, iwork_id, **kwargs):
        return CofkCollectWork.objects.create(
            upload=self.new_upload,
            iwork_id=iwork_id,
            upload_status_id=1,
            **kwargs,
        )

    def test_fields_not_carried_over_between_works(self):
        """Fields set on one work must not bleed into the next work processed in the same batch."""
        work1 = self._make_collect_work(1, date_of_work_as_marked='circa 1660', origin_as_marked='London')
        work2 = self._make_collect_work(2)

        union_work1 = create_union_work(work1, 'admin')
        union_work2 = create_union_work(work2, 'admin')

        self.assertEqual(union_work1.date_of_work_as_marked, 'circa 1660')
        self.assertEqual(union_work1.origin_as_marked, 'London')
        self.assertIsNone(union_work2.date_of_work_as_marked)
        self.assertIsNone(union_work2.origin_as_marked)

    def test_date_of_work_std_is_derived_not_left_as_sentinel(self):
        """Regression test for #863: date_of_work_std(_gregorian) have no
        matching field on CofkCollectWork, so the generic field-copy loop
        never sets them and they must be derived from the granular
        year/month/day fields instead of being left at the '9999-12-31'
        model default."""
        work = self._make_collect_work(
            1,
            date_of_work_std_year=1660,
            date_of_work_std_month=6,
            date_of_work_std_day=15,
        )

        union_work = create_union_work(work, 'admin')

        self.assertEqual(union_work.date_of_work_std, '1660-06-15')
        self.assertEqual(union_work.date_of_work_std_gregorian, '1660-06-15')


class TestUploadAuditUser(UploadIncludedTestCase):
    """Changes made by accepting an upload are audited as "<uploader's username>_upload" (#911)."""

    def setUp(self) -> None:
        super().setUp()
        self.new_upload.uploader_username = 'jsmith'
        self.new_upload.save()
        CofkUnionAuditLiteral.objects.all().delete()  # drop the rows for creating the fixtures

    def audit_users(self, table_name):
        return set(CofkUnionAuditLiteral.objects.filter(table_name=table_name)
                   .values_list('change_user', flat=True))

    def test_accept_works_audited_as_uploader(self):
        CofkUploadExcelFile(self.new_upload, self.create_excel_file(spreadsheet_data))
        works = Paginator(DisplayableCollectWork.objects.filter(upload=self.new_upload).order_by('pk'), 1000)
        context = {'work_id': 'all', 'works_page': works.get_page(1), 'username': 'admin'}

        accept_works(context, self.new_upload)

        self.assertEqual(self.audit_users('cofk_union_work'), {'jsmith_upload'})

    def test_accept_people_audited_as_uploader(self):
        CofkCollectPerson.objects.create(upload=self.new_upload, iperson_id=9001, primary_name='Isaac Newton')

        accept_people(self.new_upload, username='admin')

        self.assertEqual(self.audit_users('cofk_union_person'), {'jsmith_upload'})

    def test_accept_locations_audited_as_uploader(self):
        CofkCollectLocation.objects.create(upload=self.new_upload, location_id=1, location_name='Rome')

        accept_locations(self.new_upload, username='admin')

        self.assertEqual(self.audit_users('cofk_union_location'), {'jsmith_upload'})

    def test_accept_corrections_audited_as_uploader(self):
        work = CofkUnionWork.objects.create(work_id='work_test_audit_001', iwork_id=9901,
                                            creation_user='test', change_user='test')
        CofkUnionAuditLiteral.objects.all().delete()  # drop the rows for creating the work
        CofkCollectWorkCorrection.objects.create(upload=self.new_upload, iwork_id=9901, union_work=work,
                                                 corrections={'abstract': 'Corrected'}, upload_status_id=1)

        accept_corrections(self.new_upload, username='admin')

        self.assertEqual(self.audit_users('cofk_union_work'), {'jsmith_upload'})

    def test_upload_without_uploader_username_falls_back_to_accepting_user(self):
        """Uploads made before uploader_username existed (or by EMLO Collect) have none."""
        self.new_upload.uploader_username = None
        self.new_upload.save()
        CofkCollectPerson.objects.create(upload=self.new_upload, iperson_id=9001, primary_name='Isaac Newton')

        accept_people(self.new_upload, username='admin')

        self.assertEqual(self.audit_users('cofk_union_person'), {'admin_upload'})
