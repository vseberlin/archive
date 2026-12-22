"""Fixture-only page search for offline tests of retained evidence receipts."""
from django.conf import settings
from django.shortcuts import render

from archive_research.common import require
from ..research import extraction, workspace
from .views import unavailable


def fixture_search(request):
    require(settings.PROJECT.get('mode') == 'synthetic', 'Fixture search is disabled')
    try:
        query = request.GET.get('q', '')[:200]
        if settings.PROJECT.get('research_index'):
            from archive_research.legacy_projection import query_validated as search_query
            from ..history.feedback import read_search_base, search_findings

            roots, projection = read_search_base()
            offset = int(request.GET.get('offset', 0))
            require(offset >= 0, 'Invalid page')
            results = None
            if query.strip():
                projection, cases, finding_binding = search_findings(roots, projection)
                pinned = request.GET.get('revision')
                require(pinned is None or pinned == projection['projection_sha256'],
                        'Search projection changed. Run the search again.')
                finding_cases = finding_history = None
                if finding_binding is not None:
                    source, finding_revision = finding_binding
                    finding_history = (source['root'], source['path'])
                    assessments, evaluations = workspace.navigation_cases(
                        cases, synthetic=settings.PROJECT.get('mode') == 'synthetic')
                    finding_cases = {case.key for case in assessments + evaluations}
                results = search_query(projection, query, offset=offset, fuzzy=request.GET.get('fuzzy') == '1',
                                       finding_cases=finding_cases, finding_history=finding_history)
                if finding_history is not None:
                    for hit in results['hits']:
                        if hit['kind'] == 'finding':
                            history = hit['evidence'].get('history', {})
                            if (history.get('root'), history.get('path')) == finding_history:
                                hit['finding_revision'] = finding_revision
            return render(request, 'research_web/aggregate_search.html', {
                'query': query, 'results': results, 'projection': projection,
                'revision': projection['projection_sha256'], 'fuzzy': request.GET.get('fuzzy') == '1'})
        hits, rows, revision = extraction.search(query)
        available = sum(row['available'] for row in rows)
        return render(request, 'research_web/search.html', {
            'query': query, 'hits': hits, 'revision': revision, 'total': len(rows),
            'available': available, 'unavailable': len(rows)-available, 'configured': extraction.configured()})
    except (OSError, ValueError, KeyError, TypeError) as error:
        return unavailable(request, error)
