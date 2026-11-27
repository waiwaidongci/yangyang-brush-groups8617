from fastapi.responses import Response

from src.services.fittings import fitting_info
from src.services.reviews import review_info
from src.services.runs import export_table, get_run, run_info
from src.utils.csv_files import write_rows


def report_detail(session, run_id, actor):
    run, review = get_run(session, run_id, actor)
    payload = {**run_info(run, review), 'result': run.result, 'error': run.error,
               'review': review_info(review) if review else None}
    if run.status == 'completed' and run.result:
        fitting = fitting_info(session, run_id, actor)
        # 详情响应中去掉过大的重复 context/candidates 也无必要；保留完整结构便于验收。
        payload['fitting'] = fitting
        payload['trial'] = fitting
        payload['first_article'] = fitting
        if review and review.trial_snapshot:
            payload['trial_snapshot'] = review.trial_snapshot
    return payload


def report_csv(session, run_id, key, actor):
    table = export_table(session, run_id, key, actor)
    return Response(write_rows(table['columns'], table['rows']), media_type='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="run-{run_id}-{table["key"]}.csv"'})
