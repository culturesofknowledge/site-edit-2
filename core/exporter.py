"""
export data to csv for Emlo-frontend
"""
import csv
import logging
import re
import shutil
import tempfile
import time
import warnings
from pathlib import Path
from typing import Iterable, Callable

import requests
from django.db import models
from django.db.models import Count, Q, Exists, OuterRef
from urllib3.exceptions import InsecureRequestWarning

import person.subqueries
from cllib import thread_utils
from core import constant
from core.constant import REL_TYPE_WAS_SENT_FROM, REL_TYPE_WAS_SENT_TO, REL_TYPE_MENTION_PLACE, \
    REL_TYPE_MENTION
from core.helper import query_serv, recref_serv, date_serv, query_cache_serv, model_serv, media_serv
from core.helper.view_components import HeaderValues, DownloadCsvHandler
from core.models import CofkUnionImage, CofkUnionRelationshipType, CofkUnionComment, CofkUnionResource
from institution.models import CofkUnionInstitution
from location.models import CofkUnionLocation
from location.subqueries import create_sql_count_work_by_location
from manifestation.models import CofkUnionManifestation
from person import person_serv
from person.models import CofkUnionPerson, CofkPersonPersonMap
from work import work_serv
from work.forms import AuthorRelationChoices, AddresseeRelationChoices
from work.models import CofkUnionWork
from work.work_serv import DisplayableWork

log = logging.getLogger(__name__)
cache_username_map = {}
cached_catalogue_status = {}


def to_datetime_str(dt) -> str:
    if not dt:
        return ''
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def to_datetime_ms_str(dt) -> str:
    if not dt:
        return ''
    return dt.strftime('%Y-%m-%d %H:%M:%S.%f')


def _send_request(url, timeout=20):
    is_alive = False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            resp = requests.get(url, headers={
                'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/88.0.4324.150 Safari/537.36'
            }, timeout=timeout, verify=False)
        is_alive = resp.status_code < 400
    except Exception as e:
        log.debug(f'{type(e)} -- {str(e)}')
    return url, is_alive


def get_values_by_names(obj, names: list[str]) -> Iterable:
    for name in names:
        yield getattr(obj, name)


def obj_to_values_by_convert_map(obj, header_list, convert_map: dict) -> Iterable:
    for name in header_list:
        val_fn = convert_map.get(name, lambda o: getattr(o, name))
        yield val_fn(obj)


def always_published(*args, **kwargs):
    return 1


def is_published_work(w) -> int:
    return int(not work_serv.is_hidden_work(w, cached_catalogue_status=cached_catalogue_status))


def is_published_by_filter_work(obj, work_prefix) -> int:
    return int(obj.__class__.objects.filter(work_serv.q_hidden_works(prefix=work_prefix) &
                                            Q(pk=obj.pk)).count() == 0)


def get_mentioned_flag(recref, flag_name: str) -> int | None:
    """ inferred / uncertain flag of people / places mentioned (CofkWorkPersonMap / CofkWorkLocationMap),
    None for any other relationship """
    if recref.relationship_type not in (constant.REL_TYPE_MENTION, constant.REL_TYPE_MENTION_PLACE):
        return None
    return getattr(recref, flag_name, None)


def to_csv_pk(obj):
    return f'{model_serv.get_table_name(obj)}-{obj.pk}'


def to_db_pk(table_name, id_val):
    new_id_val = re.sub(r'^' + table_name + '-', '', id_val)
    return new_id_val


class CommentFrontendCsv(HeaderValues):

    def get_header_list(self) -> list[str]:
        return [
            'comment_id',
            'comment',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'uuid',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'comment_id': to_csv_pk,
                          'published': lambda o: is_published_by_filter_work(o, 'cofkworkcommentmap__work'),
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


class ImageFrontendCsv(HeaderValues):
    def __init__(self, objects_factory, skip_url_check=False):
        self.url_alive_checker = UrlAliveChecker(is_mock=skip_url_check)
        self.url_alive_checker.cache_all((r.image_filename for r in objects_factory()))

    def get_header_list(self) -> list[str]:
        return [
            'image_id',
            'image_filename',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'thumbnail',
            'display_order',
            'licence_details',
            'licence_url',
            'credits',
            'uuid',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'image_id': to_csv_pk,
                          'published': self._is_published,
                          'image_filename': lambda o: self._cut_img_url(o.image_filename),
                          'thumbnail': lambda o: self._cut_img_url(o.thumbnail),
                          'display_order': lambda o: f'{o.display_order:04d} {o.image_filename}',
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)

    def _cut_img_url(self, v):
        if not isinstance(v, str):
            return v
        return re.sub(r'^' + media_serv.IMG_URL, '/', v)

    def _is_published(self, obj):
        check_list = [
            ('can_be_displayed', lambda: obj.can_be_displayed not in CofkUnionImage.NOT_DISPLAYED_VALUES),
            ('work', lambda: is_published_by_filter_work(obj, 'cofkmanifimagemap__manif__work')),
            ('url', lambda: is_url_for_published(obj.image_filename, self.url_alive_checker)),
        ]
        for name, fn in check_list:
            if not fn():
                log.debug(f'not published reason[{name}] {obj}')
                return 0

        return 1


class InstFrontendCsv(HeaderValues):

    def __init__(self):
        self.inst_document_count = self.count_inst_work()

    def count_inst_work(self):
        q = work_serv.q_visible_works(prefix='cofkmanifinstmap__manif__work', check_hidden_date=False,
                                      check_published=True)
        q &= recref_serv.create_q_rel_type(constant.REL_TYPE_STORED_IN, prefix='cofkmanifinstmap')
        queryset = (CofkUnionInstitution.objects
                    .values('institution_id')
                    .annotate(count=Count('institution_id'))
                    .values_list('institution_id', 'count')
                    .filter(q)
                    )
        return dict(queryset)

    def get_header_list(self) -> list[str]:
        return [
            'institution_id',
            'institution_name',
            'institution_synonyms',
            'institution_city',
            'institution_city_synonyms',
            'institution_country',
            'institution_country_synonyms',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'uuid',
            'address',
            'latitude',
            'longitude',
            'document_count',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'institution_id': to_csv_pk,
                          'document_count': lambda o: self.inst_document_count.get(o.institution_id, 0),
                          'published': always_published,
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


class LocationFrontendCsv(HeaderValues):

    def get_header_list(self) -> list[str]:
        return [
            'location_id',
            'location_name',
            'latitude',
            'longitude',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'location_synonyms',
            'element_1_eg_room',
            'element_2_eg_building',
            'element_3_eg_parish',
            'element_4_eg_city',
            'element_5_eg_county',
            'element_6_eg_country',
            'element_7_eg_empire',
            'uuid',
            'sent_count',
            'recd_count',
            'mentioned_count',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'location_id': to_csv_pk,
                          'published': always_published,
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


class ManifFrontendCsv(HeaderValues):
    def __init__(self):
        self.lookup_doc_desc_map = query_cache_serv.create_lookup_doc_desc_map()

    def get_header_list(self) -> list[str]:
        return [
            'manifestation_id',
            'manifestation_type',
            'id_number_or_shelfmark',
            'printed_edition_details',
            'paper_size',
            'paper_type_or_watermark',
            'number_of_pages_of_document',
            'number_of_pages_of_text',
            'seal',
            'postage_marks',
            'endorsements',
            'non_letter_enclosures',
            'manifestation_creation_calendar',
            'manifestation_creation_date',
            'manifestation_creation_date_gregorian',
            'manifestation_creation_date_year',
            'manifestation_creation_date_month',
            'manifestation_creation_date_day',
            'manifestation_creation_date_inferred',
            'manifestation_creation_date_uncertain',
            'manifestation_creation_date_approx',
            'manifestation_is_translation',
            'language_of_manifestation',
            'address',
            'manifestation_incipit',
            'manifestation_excipit',
            'manifestation_ps',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'manifestation_creation_date2_year',
            'manifestation_creation_date2_month',
            'manifestation_creation_date2_day',
            'manifestation_creation_date_is_range',
            'manifestation_creation_date_as_marked',
            'opened',
            'uuid',
            'routing_mark_stamp',
            'routing_mark_ms',
            'handling_instructions',
            'stored_folded',
            'postage_costs_as_marked',
            'postage_costs',
            'non_delivery_reason',
            'date_of_receipt_as_marked',
            'manifestation_receipt_calendar',
            'manifestation_receipt_date',
            'manifestation_receipt_date_gregorian',
            'manifestation_receipt_date_year',
            'manifestation_receipt_date_month',
            'manifestation_receipt_date_day',
            'manifestation_receipt_date_inferred',
            'manifestation_receipt_date_uncertain',
            'manifestation_receipt_date_approx',
            'manifestation_receipt_date2_year',
            'manifestation_receipt_date2_month',
            'manifestation_receipt_date2_day',
            'manifestation_receipt_date_is_range',
            'accompaniments',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'manifestation_id': to_csv_pk,
                          'manifestation_type': lambda o: self.lookup_doc_desc_map.get(
                              o.manifestation_type, o.manifestation_type),
                          'published': lambda o: is_published_work(o.work),
                          'manifestation_creation_calendar': lambda o: date_serv.decode_calendar(
                              o.manifestation_creation_calendar),
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


class PersonFrontendCsv(HeaderValues):
    def get_header_list(self) -> list[str]:
        return [
            'person_id',
            'foaf_name',
            'skos_altlabel',
            'skos_hiddenlabel',
            'person_aliases',
            'date_of_birth_year',
            'date_of_birth_month',
            'date_of_birth_day',
            'date_of_birth',
            'date_of_birth_inferred',
            'date_of_birth_uncertain',
            'date_of_birth_approx',
            'date_of_death_year',
            'date_of_death_month',
            'date_of_death_day',
            'date_of_death',
            'date_of_death_inferred',
            'date_of_death_uncertain',
            'date_of_death_approx',
            'gender',
            'is_organisation',
            'iperson_id',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'further_reading',
            'date_of_birth_calendar',
            'date_of_birth_is_range',
            'date_of_birth2_year',
            'date_of_birth2_month',
            'date_of_birth2_day',
            'date_of_death_calendar',
            'date_of_death_is_range',
            'date_of_death2_year',
            'date_of_death2_month',
            'date_of_death2_day',
            'flourished',
            'flourished_calendar',
            'flourished_is_range',
            'flourished_year',
            'flourished_month',
            'flourished_day',
            'flourished2_year',
            'flourished2_month',
            'flourished2_day',
            'uuid',
            'flourished_inferred',
            'flourished_uncertain',
            'flourished_approx',
            'sent_count',
            'recd_count',
            'mentioned_count',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'person_id': to_csv_pk,
                          'foaf_name': lambda o: person_serv.decode_person(o),
                          'sent_count': lambda o: o.sent,
                          'recd_count': lambda o: o.recd,
                          'mentioned_count': lambda o: o.mentioned,
                          'published': always_published
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


def to_display_username(username: str) -> str:
    # legacy usernames (e.g. cofkbot) have no CofkUser record, export them as they are
    return cache_username_map.get(username) or username or 'Unknown User'


def creation_change_user_settings() -> dict:
    return {
        'creation_user': lambda o: to_display_username(o.creation_user),
        'change_user': lambda o: to_display_username(o.change_user),
        'creation_timestamp': lambda o: to_datetime_ms_str(o.creation_timestamp),
        'change_timestamp': lambda o: to_datetime_ms_str(o.change_timestamp),
    }


class RelTypeFrontendCsv(HeaderValues):
    def get_header_list(self) -> list[str]:
        return [
            'relationship_code',
            'desc_left_to_right',
            'desc_right_to_left',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'published': always_published,
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)


def is_http_url(url: str) -> bool:
    return isinstance(url, str) and url.strip().startswith('http')


class UrlAliveChecker:

    def __init__(self, is_mock: bool = False, n_thread=100):
        """
        Parameters
        ----------
        is_mock
            will not send request if is_mock is True, and return True for all urls
        """

        self.is_mock = is_mock
        self.n_thread = n_thread
        self.cache_urls_alive = {}

    def cache_all(self, urls: Iterable[str]):
        if self.is_mock:
            return self

        log.info('Loading cache_urls_alive...')
        urls = filter(None, urls)
        urls = (u.strip() for u in urls if is_http_url(u))
        urls = set(urls)
        self.cache_urls_alive = self._check_urls(urls, self.n_thread)

        return self

    @staticmethod
    def _check_urls(urls: Iterable[str], n_thread=100) -> dict[str, bool]:
        results = {}
        for _, (url, is_alive) in enumerate(
                thread_utils.yield_run_fn_results(_send_request, zip(urls), n_thread=n_thread)):
            results[url] = is_alive
        return results

    def is_alive(self, url: str) -> bool:
        if self.is_mock:
            return True
        return self.cache_urls_alive.get(url, False)


def is_url_for_published(url: str, url_alive_checker: UrlAliveChecker,
                         non_img_url_published=False) -> int:
    """
    non_img_url_published
        if True, a url that is neither http nor an uploaded image (e.g. missing scheme
        or free text) counts as published instead of being checked as an image file
    """
    if not url or not url.strip():
        return 1
    url = url.strip()
    if is_http_url(url):
        return int(url_alive_checker.is_alive(url))
    if non_img_url_published and media_serv.IMG_URL not in url:
        return 1
    return int(media_serv.is_img_exists_by_url(url))


class ResourceFrontendCsv(HeaderValues):
    def __init__(self, objects_factory, skip_url_check=False):
        self.url_alive_checker = UrlAliveChecker(is_mock=skip_url_check)
        self.url_alive_checker.cache_all((r.resource_url for r in objects_factory()))

    def get_header_list(self) -> list[str]:
        return [
            'resource_id',
            'resource_name',
            'resource_details',
            'resource_url',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'uuid',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'resource_id': to_csv_pk,
                          'published': self._get_published,
                          'resource_name': self._get_resource_name,
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)

    def _get_resource_name(self, obj):
        name = getattr(obj, 'resource_name', None)
        if name == 'Selden End card':
            return 'Bodleian card catalogue'
        return name

    def _get_published(self, obj):
        return is_url_for_published(obj.resource_url, self.url_alive_checker, non_img_url_published=True)


class WorkFrontendCsv(HeaderValues):
    def __init__(self):
        self.catalogue_map = query_cache_serv.create_catalogue_name_map()

    def get_header_list(self) -> list[str]:
        return [
            'work_id',
            'description',
            'date_of_work_as_marked',
            'original_calendar',
            'date_of_work_std',
            'date_of_work_std_gregorian',
            'date_of_work_std_year',
            'date_of_work_std_month',
            'date_of_work_std_day',
            'date_of_work2_std_year',
            'date_of_work2_std_month',
            'date_of_work2_std_day',
            'date_of_work_std_is_range',
            'date_of_work_inferred',
            'date_of_work_uncertain',
            'date_of_work_approx',
            'authors_as_marked',
            'addressees_as_marked',
            'authors_inferred',
            'authors_uncertain',
            'addressees_inferred',
            'addressees_uncertain',
            'destination_as_marked',
            'origin_as_marked',
            'destination_inferred',
            'destination_uncertain',
            'origin_inferred',
            'origin_uncertain',
            'abstract',
            'keywords',
            'language_of_work',
            'work_is_translation',
            'incipit',
            'explicit',
            'ps',
            'original_catalogue',
            'accession_code',
            'work_to_be_deleted',
            'iwork_id',
            'editors_notes',
            'edit_status',
            'relevant_to_cofk',
            'creation_timestamp',
            'creation_user',
            'change_timestamp',
            'change_user',
            'uuid',
            'published',
        ]

    def obj_to_values(self, obj) -> Iterable:
        convert_map = {
                          'work_id': to_csv_pk,
                          'published': is_published_work,
                          'accession_code': self._get_accession_code,
                          'original_calendar': lambda o: date_serv.decode_calendar(o.original_calendar),
                          'date_of_work_std_gregorian': lambda o: re.sub(r'^10000-', '9999-',
                                                                         o.date_of_work_std_gregorian),
                          'original_catalogue': lambda o: self.catalogue_map.get(o.original_catalogue_id,
                                                                                 'No catalogue specified'),
                      } | creation_change_user_settings()
        return obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)

    def _get_accession_code(self, obj):
        accession_code = getattr(obj, 'accession_code', None)
        if isinstance(accession_code, str) and accession_code.startswith('Selden End EAD import'):
            return accession_code.replace('Selden End EAD import', 'Bodleian card catalogue bulk import')
        return accession_code


class RelationshipFrontendCsv(HeaderValues):
    def __init__(self, csv_home_dir: str):
        csv_home_dir = Path(csv_home_dir)

        # dict format:  table_name -> { id -> published (1 or 0) }
        self.cache_published = {}
        for table_name, (id_field, published_field) in [
            ('cofk_union_work', ('work_id', 'published'),),
            ('cofk_union_image', ('image_id', 'published'),),
            ('cofk_union_resource', ('resource_id', 'published'),),
            ('cofk_union_manifestation', ('manifestation_id', 'published'),),
        ]:
            table_dict = {}
            # export_all writes files without the 'cofk_union_' prefix (e.g. work.csv)
            csv_filename = table_name.removeprefix('cofk_union_')
            with open(csv_home_dir / f'{csv_filename}.csv', mode='r') as csvfile:
                for row_dict in csv.DictReader(csvfile):
                    id_val = row_dict[id_field]
                    new_id_val = to_db_pk(table_name, id_val)
                    # assert new_id_val != id_val, f'{table_name} --- {id_val} --- {new_id_val}'
                    table_dict[new_id_val] = row_dict[published_field] == '1'

            self.cache_published[table_name] = table_dict

    def get_header_list(self) -> list[str]:
        return [
            'relationship_id',
            'left_table_name',
            'left_id_value',
            'relationship_type',
            'right_table_name',
            'right_id_value',
            'relationship_valid_from',
            'relationship_valid_till',
            'published',
            # only for people / places mentioned (work -> person / location), empty for other relationships
            'mentioned_inferred',
            'mentioned_uncertain',
        ]

    def _is_table_item_published(self, table_name: str, id_value: str) -> bool:
        if table_name not in self.cache_published:
            return True

        db_id = to_db_pk(table_name, id_value)
        return self.cache_published[table_name].get(db_id, False)

    @staticmethod
    def _get_left_right_cols(obj):
        # legacy cofk_union_relationship (and data_migration) always has person on the left,
        # even for the symmetric types that recref_settings orders as (related, person)
        if isinstance(obj, CofkPersonPersonMap):
            return CofkPersonPersonMap.person, CofkPersonPersonMap.related
        return recref_serv.get_left_right_rel_cols(obj)

    def obj_to_values(self, obj) -> Iterable:
        if isinstance(obj, dict):
            value_dict = obj
        else:
            # only table name and pk are needed, so build unsaved instances from the
            # FK ids instead of querying both objects for every row
            left_obj, right_obj = (col.field.related_model(pk=getattr(obj, col.field.attname))
                                   for col in self._get_left_right_cols(obj))
            convert_map = {
                'relationship_id': to_csv_pk,
                'left_table_name': lambda o: model_serv.get_table_name(left_obj),
                'left_id_value': lambda o: to_csv_pk(left_obj),
                'relationship_type': lambda o: f'cofk_union_relationship_type-{o.relationship_type}',
                'right_table_name': lambda o: model_serv.get_table_name(right_obj),
                'right_id_value': lambda o: to_csv_pk(right_obj),
                'relationship_valid_from': lambda o: to_datetime_str(o.from_date),
                'relationship_valid_till': lambda o: to_datetime_str(o.to_date),
                'published': always_published,
                'mentioned_inferred': lambda o: get_mentioned_flag(o, 'mentioned_inferred'),
                'mentioned_uncertain': lambda o: get_mentioned_flag(o, 'mentioned_uncertain'),
            }
            values = obj_to_values_by_convert_map(obj, self.get_header_list(), convert_map)
            value_dict = dict(zip(self.get_header_list(), values))

        # set published based on the published status of the left and right objects
        left_published = self._is_table_item_published(value_dict['left_table_name'], value_dict['left_id_value'])
        right_published = self._is_table_item_published(value_dict['right_table_name'], value_dict['right_id_value'])
        if not left_published or not right_published:
            value_dict['published'] = 0

        return [value_dict.get(k) for k in self.get_header_list()]


def q_counted_works():
    # count only the works work.csv publishes: skip works marked for deletion, works whose
    # catalogue is not to be published and works hidden by date_of_work_std 1900-01-01
    return work_serv.q_visible_works(check_published=True)


def create_location_queryset():
    queryset = CofkUnionLocation.objects
    work_q = q_counted_works()
    annotate = {
        'sent_count': create_sql_count_work_by_location([REL_TYPE_WAS_SENT_FROM], work_q=work_q),
        'recd_count': create_sql_count_work_by_location([REL_TYPE_WAS_SENT_TO], work_q=work_q),
        'mentioned_count': create_sql_count_work_by_location([REL_TYPE_MENTION_PLACE], work_q=work_q),
    }
    queryset = query_serv.update_queryset(queryset, CofkUnionLocation, annotate=annotate)
    return queryset


def create_person_queryset():
    work_q = q_counted_works()
    annotate = {
        'sent': person.subqueries.create_sql_count_work_by_person(AuthorRelationChoices.values, work_q=work_q),
        'recd': person.subqueries.create_sql_count_work_by_person(AddresseeRelationChoices.values, work_q=work_q),
        'mentioned': person.subqueries.create_sql_count_work_by_person([REL_TYPE_MENTION], work_q=work_q),
    }
    return query_serv.update_queryset(CofkUnionPerson.objects, CofkUnionPerson, annotate=annotate)


def preloaded_csv_settings(objects_factory, target_csv_type_factory, model_class, skip_url_check=False):
    return (
        objects_factory,
        lambda: target_csv_type_factory(objects_factory, skip_url_check=skip_url_check),
        model_class,
    )


def find_all_recrefs():
    for recref_class in recref_serv.find_all_recref_class():
        # skip orphan rows whose linked record no longer exists (FK constraints
        # can be bypassed, e.g. data_migration runs with session_replication_role = 'replica')
        valid = Q()
        for member in recref_serv.get_bounded_members(recref_class):
            field = member.field
            valid &= Q(Exists(field.related_model.objects.filter(pk=OuterRef(field.attname))))

        n_orphans = recref_class.objects.exclude(valid).count()
        if n_orphans:
            log.warning(f'skipping {n_orphans} orphan relationships in [{recref_class._meta.db_table}]')

        for r in recref_class.objects.filter(valid).iterator():
            yield r

    # manif, work relationship
    # skip manifestations without a work (work_id is null or the work no longer exists)
    work_exists = Exists(CofkUnionWork.objects.filter(pk=OuterRef('work_id')))
    manifs = CofkUnionManifestation.objects.annotate(work_exists=work_exists)
    n_orphans = manifs.filter(work_exists=False).count()
    if n_orphans:
        log.warning(f'skipping {n_orphans} manifestations without a work in [is_manifestation_of]')

    for manif in manifs.filter(work_exists=True).iterator():
        manif: CofkUnionManifestation
        fake_work = CofkUnionWork(pk=manif.work_id)
        yield {
            'relationship_id': f'{manif.pk}-{manif.work_id}',
            'left_table_name': model_serv.get_table_name(manif),
            'left_id_value': to_csv_pk(manif),
            'relationship_type': f'cofk_union_relationship_type-{constant.REL_TYPE_IS_MANIF_OF}',
            'right_table_name': model_serv.get_table_name(fake_work),
            'right_id_value': to_csv_pk(fake_work),
            'relationship_valid_from': '',
            'relationship_valid_till': '',
            'published': 1,
        }


def export_all(output_dir: str = '.', skip_url_check=False, module: str = None,
               clear_output_dir=False):
    """clear_output_dir: delete everything else in output_dir once the new
    files are generated, before publishing them, so only this run's files remain."""
    if skip_url_check:
        log.warning('skip_url_check is True, will not check if url is alive')

    start_time = time.time()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # write into a staging subdirectory first, and only publish (via atomic
    # per-file replace) once every file has been generated successfully --
    # a failed/partial run must never leave output_dir with a mix of fresh
    # and stale-from-a-previous-run files. Staging must live inside
    # output_dir (not just alongside it) so the final replace() is on the
    # same filesystem/mount and therefore atomic and cheap.
    # The staging dir is unique per run, so a concurrent export into the same
    # output_dir (another `manage.py exporter`, or the scheduled one) can't
    # delete it from under us.
    staging_dir = Path(tempfile.mkdtemp(prefix='.staging-', dir=output_dir))

    global cache_username_map
    cache_username_map = query_cache_serv.create_username_map()
    global cached_catalogue_status
    cached_catalogue_status = query_cache_serv.create_catalogue_status_map()

    settings = [
        preloaded_csv_settings(
            lambda: CofkUnionResource.objects.iterator(),
            ResourceFrontendCsv, CofkUnionResource,
            skip_url_check=skip_url_check,
        ),
        (lambda: CofkUnionComment.objects.iterator(),
         CommentFrontendCsv, CofkUnionComment),
        (lambda: CofkUnionInstitution.objects.iterator(),
         InstFrontendCsv, CofkUnionInstitution),
        (lambda: create_location_queryset().iterator(),
         LocationFrontendCsv, CofkUnionLocation),
        (lambda: CofkUnionManifestation.objects.iterator(),
         ManifFrontendCsv, CofkUnionManifestation),
        (lambda: create_person_queryset().iterator(chunk_size=2000),
         PersonFrontendCsv, CofkUnionPerson),
        (lambda: CofkUnionRelationshipType.objects.iterator(),
         RelTypeFrontendCsv, CofkUnionRelationshipType),
        (lambda: DisplayableWork.objects.iterator(),
         WorkFrontendCsv, CofkUnionWork),
        preloaded_csv_settings(
            lambda: CofkUnionImage.objects.iterator(),
            ImageFrontendCsv, CofkUnionImage,
            skip_url_check=skip_url_check,
        ),

        # relationship csv must be last, because it uses data from other csvs.
        # it must read them back from staging_dir -- this run's fresh output,
        # not output_dir's previous run -- since that's the whole point of
        # building it last.
        (find_all_recrefs,
         lambda: RelationshipFrontendCsv(staging_dir),
         'cofk_union_relationship'),
    ]
    try:
        for objects_factory, target_csv_type_factory, name_item in settings:
            objects_factory: Callable[[], Iterable]
            target_csv_type_factory: Callable[[], HeaderValues]
            name_item: str | models.Model

            filename = name_item if isinstance(name_item, str) else name_item._meta.db_table
            if filename.startswith('cofk_union_'):
                filename = filename[len('cofk_union_'):]

            if module and filename != module:
                log.info(f'skipping {filename} (filtering for module={module})')
                continue

            csv_path = staging_dir / f'{filename}.csv'
            log.info(f'exporting to {csv_path}')
            DownloadCsvHandler(target_csv_type_factory()).create_csv_file(
                objects_factory(),
                csv_path)

        if clear_output_dir:
            for old_path in output_dir.iterdir():
                if old_path == staging_dir:
                    continue
                log.info(f'removing previous export file {old_path}')
                if old_path.is_dir() and not old_path.is_symlink():
                    shutil.rmtree(old_path)
                else:
                    old_path.unlink()

        # every file generated successfully -- publish them all atomically
        for tmp_file in staging_dir.iterdir():
            tmp_file.replace(output_dir / tmp_file.name)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    log.info(f'exported all in {(time.time() - start_time) / 60:.2f} minutes')
