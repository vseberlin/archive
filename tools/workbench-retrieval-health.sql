-- Read-only notebook checks for the configured workbench database.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

-- An empty result means all recorded import counts match the projection.
WITH expected AS (
    SELECT i.unit, e.key AS kind, e.value::bigint AS n
    FROM workbench.unit_import AS i
    CROSS JOIN LATERAL jsonb_each_text(i.source_counts) AS e
), actual AS (
    SELECT unit, kind, count(*) AS n FROM workbench.record GROUP BY unit, kind
)
SELECT unit, kind, e.n AS expected_rows, a.n AS actual_rows
FROM expected AS e FULL JOIN actual AS a USING (unit, kind)
WHERE e.n IS DISTINCT FROM a.n ORDER BY unit, kind;

-- Dimension consistency and zero norms per compatible space.
SELECT vector_space, array_agg(DISTINCT vector_dims(embedding)
                               ORDER BY vector_dims(embedding)) AS dimensions,
       count(*) AS vectors,
       count(*) FILTER (WHERE vector_norm(embedding) = 0) AS zero_vectors
FROM workbench.record
WHERE embedding IS NOT NULL AND vector_space IS NOT NULL
GROUP BY vector_space ORDER BY vector_space;

-- Unassigned spaces grouped by unit and producer.
SELECT unit, kind, COALESCE(payload->>'method',kind) AS producer_method,
       vector_dims(embedding) AS dimensions,
       count(*) AS vectors, count(*) FILTER (WHERE vector_norm(embedding)=0) AS zero_vectors
FROM workbench.record
WHERE embedding IS NOT NULL AND vector_space IS NULL
GROUP BY 1,2,3,4 ORDER BY 1,2,3,4;

-- Distinct parent objects reached by each image or crop cohort.
SELECT unit,kind,count(*) AS vectors,
       count(DISTINCT COALESCE(payload->>'object_key',payload->>'record_key')) AS parent_objects,
       count(DISTINCT payload#>>'{source,path}') AS source_paths
FROM workbench.record
WHERE embedding IS NOT NULL AND vector_space IS NOT NULL
GROUP BY unit,kind ORDER BY unit,kind;

-- Newspaper crop IDs missing the compatible OpenCLIP baseline.
WITH encoded AS MATERIALIZED (
    SELECT DISTINCT payload->>'region_key' AS id
    FROM workbench.record
    WHERE unit = 'wf-sender' AND kind = 'embedding'
      AND payload->>'image_role' = 'newspaper-crop'
      AND vector_space = 'openclip:ViT-B-32:ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6:letterbox-224-mean:512'
      AND embedding IS NOT NULL AND vector_dims(embedding) = 512
)
SELECT count(*) AS missing_clip_crops
FROM workbench.record r
WHERE r.unit = 'wf-sender' AND r.kind = 'region' AND r.payload->>'method' = 'wf-figure'
  AND NOT EXISTS (SELECT FROM encoded e WHERE e.id = r.record_key);

-- Equal binary vectors across distinct image or crop IDs. These are review leads.
WITH vectors AS (
  SELECT COALESCE(vector_space, unit || ' / ' ||
                  COALESCE(payload->>'method',kind) || ' / unassigned') AS cohort,
         vector_dims(embedding) AS dimensions,
         encode(sha256(vector_send(embedding)), 'hex') AS vector_sha256,
         CASE WHEN kind = 'extract.figure' THEN
              jsonb_build_array(unit, payload->>'record_key', payload#>>'{source,path}',
                                payload#>>'{result,key}')
              ELSE jsonb_build_array(unit, COALESCE(payload->>'region_key',
                        payload->>'object_key', payload->>'record_key',
                        payload#>>'{content,record_key}', payload#>>'{source,path}',
                        payload#>>'{content,source_path}', record_key)) END AS uid
  FROM workbench.record
  WHERE embedding IS NOT NULL
)
SELECT cohort, dimensions, vector_sha256, count(DISTINCT uid) AS distinct_uids,
       jsonb_agg(DISTINCT uid ORDER BY uid) AS uids
FROM vectors
GROUP BY cohort, dimensions, vector_sha256 HAVING count(DISTINCT uid) > 1
ORDER BY distinct_uids DESC, vector_sha256, cohort;

-- Candidate text coverage with source, page and positive in-bounds box checks.
WITH
copies AS MATERIALIZED (
    SELECT record_key, payload,
           payload->>'page_key' AS page_id,
           payload->>'disposition' AS disposition,
           payload->'box_pdf_pt_xyxy' AS box
    FROM workbench.record
    WHERE unit = 'wf-sender' AND kind = 'region' AND payload->>'method' = 'wf-figure'
), pages AS MATERIALIZED (
    SELECT record_key, payload, payload->'pdf_dimensions_pt' AS size
    FROM workbench.record
    WHERE unit = 'wf-sender' AND kind = 'page'
), positioned AS MATERIALIZED (
    SELECT copies.*, p.record_key AS parent_key, p.size,
           CASE WHEN jsonb_typeof(copies.box) = 'array' AND jsonb_typeof(p.size) = 'array' THEN
               CASE WHEN jsonb_array_length(copies.box) = 4 AND jsonb_array_length(p.size) = 2 AND
                         NOT EXISTS (
                             SELECT FROM jsonb_array_elements(copies.box || p.size) AS coordinates(value)
                             WHERE jsonb_typeof(value) <> 'number'
                         ) THEN
                   0 <= (copies.box->>0)::numeric AND
                   (copies.box->>0)::numeric < (copies.box->>2)::numeric AND
                   (copies.box->>2)::numeric <= (p.size->>0)::numeric AND
                   0 <= (copies.box->>1)::numeric AND
                   (copies.box->>1)::numeric < (copies.box->>3)::numeric AND
                   (copies.box->>3)::numeric <= (p.size->>1)::numeric
               END
           END AS crop_valid
    FROM copies
    LEFT JOIN pages p
      ON p.record_key = 'wf-sender:page:[' || to_json(copies.page_id)::text || ']'
     AND p.payload->'source' = copies.payload->'source'
), linked AS (
    SELECT positioned.record_key, positioned.parent_key, positioned.page_id, positioned.disposition,
           positioned.crop_valid, positioned.size, positioned.payload->'source' AS source,
           candidate.id AS candidate_id, c.record_key AS caption_key, c.search_text, c.box AS caption_box,
           c.search_text ~ '[^[:space:]]' AS nonblank,
           CASE WHEN jsonb_typeof(c.box) = 'array' AND jsonb_typeof(positioned.size) = 'array' THEN
               CASE WHEN jsonb_array_length(c.box) = 4 AND jsonb_array_length(positioned.size) = 2 AND
                         NOT EXISTS (
                             SELECT FROM jsonb_array_elements(c.box || positioned.size) AS coordinates(value)
                             WHERE jsonb_typeof(value) <> 'number'
                         ) THEN
                   0 <= (c.box->>0)::numeric AND
                   (c.box->>0)::numeric < (c.box->>2)::numeric AND
                   (c.box->>2)::numeric <= (positioned.size->>0)::numeric AND
                   0 <= (c.box->>1)::numeric AND
                   (c.box->>1)::numeric < (c.box->>3)::numeric AND
                   (c.box->>3)::numeric <= (positioned.size->>1)::numeric
               END
           END AS caption_box_valid
    FROM positioned
    LEFT JOIN LATERAL jsonb_array_elements_text(positioned.payload->'caption_candidates') AS candidate(id) ON true
    LEFT JOIN LATERAL (
        SELECT record_key, search_text, payload->'box_pdf_pt_xyxy' AS box
        FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'passage'
          AND record_key = 'wf-sender:passage:["caption",' || to_json(positioned.page_id)::text
                           || ',' || to_json(candidate.id)::text || ']'
          AND payload->>'method' = 'caption'
          AND payload->'source' = positioned.payload->'source'
        LIMIT 1
    ) c ON candidate.id IS NOT NULL
), per_crop AS MATERIALIZED (
    SELECT record_key, parent_key, page_id, source, disposition, crop_valid,
           count(candidate_id) AS candidate_count,
           count(caption_key) AS joined_count,
           count(*) FILTER (WHERE nonblank) AS nonblank_count,
           count(*) FILTER (WHERE nonblank AND caption_box_valid) AS located_count
    FROM linked
    GROUP BY record_key, parent_key, page_id, source, disposition, crop_valid
), totals AS (
    SELECT jsonb_build_object(
        'disposition', CASE WHEN grouping(disposition) = 1 THEN 'ALL' ELSE disposition END,
        'crops', count(*),
        'pages_with_crops', count(DISTINCT parent_key),
        'crops_with_parent', count(*) FILTER (WHERE parent_key IS NOT NULL),
        'crops_with_valid_box', count(*) FILTER (WHERE crop_valid),
        'crops_with_candidate_id', count(*) FILTER (WHERE candidate_count > 0),
        'crops_with_joined_caption', count(*) FILTER (WHERE joined_count > 0),
        'crops_with_joined_nonblank_caption', count(*) FILTER (WHERE nonblank_count > 0),
        'crops_with_nonblank_caption_and_valid_crop', count(*) FILTER (WHERE nonblank_count > 0 AND crop_valid),
        'pages_with_nonblank_caption_and_valid_crop', count(DISTINCT parent_key) FILTER (WHERE nonblank_count > 0 AND crop_valid),
        'crops_with_valid_crop_and_located_nonblank_caption', count(*) FILTER (WHERE located_count > 0 AND crop_valid),
        'pages_with_valid_crop_and_located_nonblank_caption', count(DISTINCT parent_key) FILTER (WHERE located_count > 0 AND crop_valid),
        'crops_with_multiple_joined_nonblank', count(*) FILTER (WHERE nonblank_count > 1),
        'candidate_links', sum(candidate_count),
        'joined_links', sum(joined_count),
        'joined_nonblank_links', sum(nonblank_count),
        'located_nonblank_links', sum(located_count)
    ) AS result
    FROM per_crop
    GROUP BY GROUPING SETS ((), (disposition))
)
SELECT result FROM totals ORDER BY result->>'disposition';

COMMIT;
