/* Optional inner loop for the existing RootSIFT signature search.
 * The Python caller supplies contiguous little-endian rows of eight 16-bit
 * words and the signed 64-bit offsets for one contiguous set of views.
 * Return one byte per (query feature, view): zero or 1 + minimum distance.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { BANDS = 8, BYTES = 16, MAX_QUERY = 4096, MAX_OUTPUT = 128 * 1024 * 1024 };

static inline uint16_t word(const unsigned char *p, int band) {
    uint16_t w;
    memcpy(&w, p + 2 * band, sizeof w);
    return w;
}

static inline unsigned hamming(const unsigned char *a, const unsigned char *b) {
    uint64_t x[2], y[2];
    memcpy(x, a, sizeof x);
    memcpy(y, b, sizeof y);
    return __builtin_popcountll(x[0] ^ y[0]) + __builtin_popcountll(x[1] ^ y[1]);
}

typedef struct {
    uint16_t head[BANDS][65536];
    uint16_t next[BANDS][2 * MAX_QUERY];
} Probes;

/* Use the hardware population count when available, retaining a baseline
 * implementation on older x86 processors. No AVX requirement. */
#if defined(__GNUC__) && !defined(__clang__) && defined(__x86_64__)
__attribute__((target_clones("popcnt", "default")))
#endif
static void scan(Probes *table, const unsigned char *codes,
                 const unsigned char *query, const unsigned char *flip, int nq,
                 const int64_t *offset, Py_ssize_t views, unsigned char *out) {
    for (int band = 0; band < BANDS; ++band) {
        for (int q = 0; q < nq; ++q) {
            uint16_t w = word(query + q * BYTES, band);
            uint16_t alt = w ^ word(flip + q * BYTES, band);
            /* One-based chains keep zero available for a missing probe.
             * Multiple descriptors can have either of the same two words. */
            table->next[band][2*q] = table->head[band][w];
            table->head[band][w] = 2*q + 1;
            table->next[band][2*q+1] = table->head[band][alt];
            table->head[band][alt] = 2*q + 2;
        }
    }

    /* Reuse each block of signatures across bands while it is in cache. */
    for (Py_ssize_t start = 0, end; start < views; start = end) {
        end = start + 1;
        while (end < views && offset[end+1] - offset[start] <= 8192)
            ++end;
        for (int band = 0; band < BANDS; ++band) {
            const uint16_t *head = table->head[band], *next = table->next[band];
            for (Py_ssize_t col = start; col < end; ++col) {
                for (int64_t j = offset[col]; j < offset[col+1]; ++j) {
                    const unsigned char *code = codes + BYTES * j;
                    for (int i = head[word(code, band)]; i; i = next[i-1]) {
                        int q = (i-1) / 2;
                        unsigned d = hamming(code, query + BYTES * q);
                        if (d <= 37) {
                            unsigned char *cell = out + q * views + col;
                            if (!*cell || d+1 < *cell)
                                *cell = d+1;
                        }
                    }
                }
            }
        }
    }
}

static PyObject *matches(PyObject *self, PyObject *args) {
    (void)self;
    Py_buffer codes, query, flip, offsets;
    if (!PyArg_ParseTuple(args, "y*y*y*y*:matches", &codes, &query, &flip, &offsets))
        return NULL;
    PyObject *result = NULL;
    int64_t *offset = NULL;
    Probes *table = NULL;
    Py_ssize_t views = offsets.len / 8 - 1, nq = query.len / BYTES;
    if (codes.len % BYTES || query.len % BYTES || flip.len != query.len ||
            nq < 1 || nq > MAX_QUERY || offsets.len % 8 ||
            views < 1 || views > 100000 || views > MAX_OUTPUT / nq) {
        PyErr_SetString(PyExc_ValueError, "Invalid SIFT scan layout");
        goto done;
    }
    /* Copy the bounds before releasing the GIL. Mutable input can never
     * change the ranges used by the scan after validation. */
    offset = malloc(offsets.len);
    table = calloc(1, sizeof *table);
    if (!offset || !table) {
        PyErr_NoMemory();
        goto done;
    }
    memcpy(offset, offsets.buf, offsets.len);
    if (offset[0] != 0 || offset[views] != codes.len / BYTES) {
        PyErr_SetString(PyExc_ValueError, "Invalid SIFT scan bounds");
        goto done;
    }
    for (Py_ssize_t i = 0; i < views; ++i) {
        if (offset[i] > offset[i+1]) {
            PyErr_SetString(PyExc_ValueError, "Unordered SIFT scan offsets");
            goto done;
        }
    }
    result = PyBytes_FromStringAndSize(NULL, nq * views);
    if (result) {
        unsigned char *out = (unsigned char *)PyBytes_AS_STRING(result);
        Py_BEGIN_ALLOW_THREADS
        memset(out, 0, nq * views);
        scan(table, codes.buf, query.buf, flip.buf, (int)nq, offset, views, out);
        Py_END_ALLOW_THREADS
    }
done:
    free(table);
    free(offset);
    PyBuffer_Release(&codes);
    PyBuffer_Release(&query);
    PyBuffer_Release(&flip);
    PyBuffer_Release(&offsets);
    return result;
}

static PyMethodDef methods[] = {
    {"matches", matches, METH_VARARGS, "Minimum signature distances for retained SIFT views."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "_sift_scan",
    .m_size = -1,
    .m_methods = methods,
};

PyMODINIT_FUNC PyInit__sift_scan(void) {
    return PyModule_Create(&module);
}
