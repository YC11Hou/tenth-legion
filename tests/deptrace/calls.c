// Tells a Python callback of the first call of every function, through the profile hook, which unlike sys.settrace costs nothing per opcode.
#include <Python.h>
#include <frameobject.h>

static PyObject *first;
static void **slots;
static size_t mask, used;

// Open addressing on the code object's address; returns 1 when PTR was there already, -1 without memory.
static int known(void *ptr) {
    if (used * 2 >= mask) {
        size_t size = mask ? (mask + 1) * 2 : 8192;
        void **next = calloc(size, sizeof(void *));
        if (!next) return -1;
        for (size_t i = 0; slots && i <= mask; i++)
            if (slots[i]) {
                size_t at = ((size_t)slots[i] >> 4) & (size - 1);
                while (next[at]) at = (at + 1) & (size - 1);
                next[at] = slots[i];
            }
        free(slots);
        slots = next;
        mask = size - 1;
    }
    size_t at = ((size_t)ptr >> 4) & mask;
    for (; slots[at]; at = (at + 1) & mask)
        if (slots[at] == ptr) return 1;
    slots[at] = ptr;
    used++;
    return 0;
}

static int on_event(PyObject *self, PyFrameObject *frame, int what, PyObject *arg) {
    if (what != PyTrace_CALL || known(frame->f_code)) return 0;
    Py_INCREF(frame->f_code);                  // kept for good, so its address never names another function
    PyObject *type, *value, *tb;
    PyErr_Fetch(&type, &value, &tb);
    Py_XDECREF(PyObject_CallFunctionObjArgs(first, (PyObject *)frame, NULL));
    PyErr_Restore(type, value, tb);            // also drops what FIRST raised
    return 0;
}

static PyObject *attach(PyObject *self, PyObject *args) {
    PyEval_SetProfile(on_event, NULL);
    Py_RETURN_NONE;
}

static PyObject *start(PyObject *self, PyObject *fn) {
    Py_INCREF(fn);
    Py_XSETREF(first, fn);
    PyEval_SetProfile(on_event, NULL);
    Py_RETURN_NONE;
}

static PyMethodDef methods[] = {{"start", start, METH_O, "start(first): call first(frame) on every function's first call"},
                                {"attach", attach, METH_VARARGS, "for threading.setprofile"}, {NULL}};
static struct PyModuleDef mod = {PyModuleDef_HEAD_INIT, "calls", NULL, -1, methods};

PyMODINIT_FUNC PyInit_calls(void) {
    return PyModule_Create(&mod);
}
