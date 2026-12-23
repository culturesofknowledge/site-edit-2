from django.db.models import Count, Q
from django.db.models.expressions import OuterRef
from django.db.models.functions import Coalesce

from person.models import CofkUnionPerson
from work.models import CofkUnionWork


def create_sql_count_work_by_person(rel_type_list, work_q: Q = None, distinct_works=False):
    """
    work_q
        if given, only count works matching this filter (relative to CofkUnionWork)
    distinct_works
        count each work once, even if it links the same person more than once
        (e.g. was_addressed_to and intended_for); otherwise count relationship rows
    """
    filters = {}
    if work_q is not None:
        filters['cofkworkpersonmap__work__in'] = CofkUnionWork.objects.filter(work_q).values('pk')
    if distinct_works:
        n_work = Count('cofkworkpersonmap__work', distinct=True)
    else:
        n_work = Count('pk')
    queryset = CofkUnionPerson.objects.filter(
        cofkworkpersonmap__person_id=OuterRef('pk'),
        cofkworkpersonmap__relationship_type__in=rel_type_list,
        **filters,
    ).values('pk').annotate(n_work=n_work).values_list('n_work')
    return Coalesce(queryset, 0)


