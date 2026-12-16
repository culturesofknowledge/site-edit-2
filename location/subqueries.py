from django.db.models import OuterRef, Count, Q
from django.db.models.functions import Coalesce

from location.models import CofkUnionLocation
from work.models import CofkUnionWork


def create_sql_count_work_by_location(rel_type_list, work_q: Q = None):
    """
    work_q
        if given, only count works matching this filter (relative to CofkUnionWork)
    """
    filters = {}
    if work_q is not None:
        filters['cofkworklocationmap__work__in'] = CofkUnionWork.objects.filter(work_q).values('pk')
    queryset = CofkUnionLocation.objects.filter(
        cofkworklocationmap__location_id=OuterRef('pk'),
        cofkworklocationmap__relationship_type__in=rel_type_list,
        **filters,
    ).values('location_id').annotate(n_work=Count('location_id')).values_list('n_work')
    return Coalesce(queryset, 0)
