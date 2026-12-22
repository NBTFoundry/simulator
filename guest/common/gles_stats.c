/* SPDX-License-Identifier: MPL-2.0 */
/*
 * What a program draws, as text: with NBT_SIM_GL_STATS=1 the library writes
 * /tmp/sim-gl.<pid>.log when a frame is presented, once a second at most. One
 * line per GL program that drew since the start: draw calls, vertices, those of
 * the last frame it drew in, the blend state, the texture of unit 0 with its
 * format and size, the values last given to its uniforms, and the extent of each attribute it reads
 * from a buffer (the smallest and largest of each component: where a mesh lies before its matrices).
 * Answers "is it drawn at all, with which colour, from which picture, how big" when something is
 * missing on the panel.
 *
 * Included by libglesv2.c. The entry points below replace the generated ones
 * (tools/gen_gles2_exports.py, HOOKED), which they call as sim_raw_<name>.
 */

#define ST_PROGRAMS 160
#define ST_UNIFORMS 24
#define ST_UNITS 4            /* texture units reported */
#define ST_TEXTURES 1024
#define ST_NAME 40
#define ST_ATTRIBS 8
#define ST_BUFFERS 512
#define ST_BUFFER_MAX (4 << 20)   /* bytes kept of one buffer */
#define ST_BUFFER_TOTAL (64 << 20) /* and of all of them */

struct st_uniform {
    GLint location;
    char name[ST_NAME];
    int count;          /* values held: 0 = never set */
    int integer;
    float v[16];
};

struct st_attrib {
    GLint index;
    char name[ST_NAME];
    int seen;           /* components measured: 0 = not drawn from a buffer yet */
    float lo[4], hi[4];
    GLuint buffer;      /* the last one measured, and where in it: measured once */
    uintptr_t offset;
    size_t size;
};

struct st_program {
    GLuint id;
    struct st_attrib a[ST_ATTRIBS];
    int na;
    unsigned draws, vertices;
    unsigned frame, frame_draws;  /* the last frame it drew in, and its draws there */
    GLuint texture[ST_UNITS];  /* the units' at its last draw */
    int blend;
    GLenum src, dst;
    struct st_uniform u[ST_UNIFORMS];
    int nu;
};

struct st_texture {
    GLuint id;
    GLenum format;
    int w, h;
};

static int st_every = -1;           /* 0 = off */
static unsigned st_frames;
static time_t st_written;
static struct st_program st_prog[ST_PROGRAMS];
static int st_nprog;
static struct st_texture st_tex[ST_TEXTURES];
static int st_ntex;
static struct st_program *st_cur;
/* Copies of the buffers' contents, to measure what the attributes read. */
static struct st_buffer { GLuint id; uint8_t *data; size_t size; } st_buf[ST_BUFFERS];
static size_t st_buf_total;
static GLuint st_array_buffer;
static struct st_pointer { GLuint buffer; GLint size; GLenum type; GLsizei stride; uintptr_t offset; } st_ptr[16];
static GLuint st_bound[8];
static unsigned st_unit;
static int st_blend;
static GLenum st_src = 1, st_dst = 0;

static int st_on(void)
{
    if (st_every < 0) {
        const char *e = getenv("NBT_SIM_GL_STATS");
        st_every = e && *e && *e != '0';
    }
    return st_every;
}

static struct st_program *st_program(GLuint id)
{
    int i;
    for (i = 0; i < st_nprog; i++) {
        if (st_prog[i].id == id) return &st_prog[i];
    }
    if (!id || st_nprog == ST_PROGRAMS) return NULL;
    memset(&st_prog[st_nprog], 0, sizeof st_prog[0]);
    st_prog[st_nprog].id = id;
    return &st_prog[st_nprog++];
}

static struct st_texture *st_texture(GLuint id, int make)
{
    int i;
    for (i = 0; i < st_ntex; i++) {
        if (st_tex[i].id == id) return &st_tex[i];
    }
    if (!make || !id || st_ntex == ST_TEXTURES) return NULL;
    memset(&st_tex[st_ntex], 0, sizeof st_tex[0]);
    st_tex[st_ntex].id = id;
    return &st_tex[st_ntex++];
}

static const char *st_format(GLenum f)
{
    static char other[16];
    switch (f) {
    case 0x1906: return "ALPHA";
    case 0x1907: return "RGB";
    case 0x1908: return "RGBA";
    case 0x1909: return "LUMINANCE";
    case 0x190A: return "LUMINANCE_ALPHA";
    case 0: return "no picture";
    default: snprintf(other, sizeof other, "0x%04x", (unsigned)f); return other;
    }
}

static void st_set(GLint location, int count, const GLfloat *f, const GLint *n)
{
    int i, k;
    if (!st_on() || !st_cur || location < 0) return;
    for (i = 0; i < st_cur->nu; i++) {
        struct st_uniform *u = &st_cur->u[i];
        if (u->location != location) continue;
        u->count = count > 16 ? 16 : count;
        u->integer = n != NULL;
        for (k = 0; k < u->count; k++) u->v[k] = f ? f[k] : (float)n[k];
        return;
    }
}

static struct st_buffer *st_buffer(GLuint id, int make)
{
    int i, free_slot = -1;
    for (i = 0; i < ST_BUFFERS; i++) {
        if (st_buf[i].id == id && id) return &st_buf[i];
        if (!st_buf[i].id && free_slot < 0) free_slot = i;
    }
    if (!make || free_slot < 0 || !id) return NULL;
    st_buf[free_slot].id = id;
    return &st_buf[free_slot];
}

static void st_attrib_name(GLuint program, GLint index, const char *name)
{
    struct st_program *p = st_program(program);
    int i;
    if (!p || index < 0 || !name) return;
    for (i = 0; i < p->na; i++) {
        if (p->a[i].index == index) return;
    }
    if (p->na < ST_ATTRIBS) {
        struct st_attrib *a = &p->a[p->na++];
        memset(a, 0, sizeof *a);
        a->index = index;
        snprintf(a->name, sizeof a->name, "%s", name);
    }
}

/* The extent of each named float attribute the current program reads from a buffer: over the
 * whole buffer from the attribute's offset, as the indices are not followed. */
static void st_measure(void)
{
    int i, k;
    for (i = 0; i < st_cur->na; i++) {
        struct st_attrib *a = &st_cur->a[i];
        const struct st_pointer *ptr = a->index >= 0 && a->index < 16 ? &st_ptr[a->index] : NULL;
        const struct st_buffer *b = ptr && ptr->buffer ? st_buffer(ptr->buffer, 0) : NULL;
        size_t step, at;
        if (!b || !b->data || ptr->type != 0x1406 /* GL_FLOAT */ || ptr->size < 1 || ptr->size > 4) continue;
        if (a->buffer == ptr->buffer && a->offset == ptr->offset && a->size == b->size) continue;
        a->buffer = ptr->buffer;
        a->offset = ptr->offset;
        a->size = b->size;
        step = ptr->stride ? (size_t)ptr->stride : (size_t)ptr->size * 4u;
        for (at = ptr->offset; at + (size_t)ptr->size * 4u <= b->size; at += step) {
            float v[4];
            memcpy(v, b->data + at, (size_t)ptr->size * 4u);
            for (k = 0; k < ptr->size; k++) {
                if (!a->seen || v[k] < a->lo[k]) a->lo[k] = v[k];
                if (!a->seen || v[k] > a->hi[k]) a->hi[k] = v[k];
            }
            a->seen = ptr->size;
        }
    }
}

static void st_draw(GLsizei count)
{
    if (!st_on() || !st_cur) return;
    st_measure();
    st_cur->draws++;
    if (st_cur->frame != st_frames) {
        st_cur->frame = st_frames;
        st_cur->frame_draws = 0;
    }
    st_cur->frame_draws++;
    st_cur->vertices += count > 0 ? (unsigned)count : 0u;
    memcpy(st_cur->texture, st_bound, sizeof st_cur->texture);
    st_cur->blend = st_blend;
    st_cur->src = st_src;
    st_cur->dst = st_dst;
}

/* Called for each presented frame (sim_gles_flush_swap). */
/* The runs: each is one round trip to the host (a call that returns a value,
 * a full buffer or the end of a frame). */
static unsigned st_runs;
static uint64_t st_run_ns, st_run_bytes;

static uint64_t st_run_begin(void)
{
    struct timespec ts;
    if (!st_on()) return 0;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

static void st_run_end(uint64_t t0, uint32_t bytes)
{
    struct timespec ts;
    if (!t0) return;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    st_run_ns += (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec - t0;
    st_run_bytes += bytes;
    st_runs++;
}

static void st_frame(void)
{
    char path[64];
    FILE *f;
    int i, k, j;
    time_t now;
    if (!st_on()) return;
    st_frames++;
    now = time(NULL);
    if (now == st_written) return;
    st_written = now;
    snprintf(path, sizeof path, "/tmp/sim-gl.%d.log", (int)getpid());
    f = fopen(path, "w");
    if (!f) return;
    fprintf(f, "frames %u, %u runs, %u ms in runs, %u KiB of commands\n", st_frames, st_runs,
            (unsigned)(st_run_ns / 1000000u), (unsigned)(st_run_bytes / 1024u));
    fprintf(f, "waits:");
    for (i = 0; i < ST_WAITS; i++) {
        if (st_wait_count[i]) fprintf(f, " %s %u", st_wait_name[i], st_wait_count[i]);
    }
    fprintf(f, "\n");
    for (i = 0; i < st_nprog; i++) {
        struct st_program *p = &st_prog[i];
        if (!p->draws) continue;
        fprintf(f, "program %u: %u draws, %u vertices, last in frame %u (%u draws), blend %s", (unsigned)p->id,
                p->draws, p->vertices, p->frame + 1u, p->frame_draws, p->blend ? "on" : "off");
        if (p->blend) fprintf(f, " 0x%04x 0x%04x", (unsigned)p->src, (unsigned)p->dst);
        for (k = 0; k < ST_UNITS; k++) {
            const struct st_texture *t = st_texture(p->texture[k], 0);
            if (!p->texture[k]) continue;
            fprintf(f, k ? "; unit %d: %u (%s %dx%d)" : ", texture unit %d: %u (%s %dx%d)", k, (unsigned)p->texture[k],
                    st_format(t ? t->format : 0), t ? t->w : 0, t ? t->h : 0);
        }
        fprintf(f, "\n");
        for (k = 0; k < p->nu; k++) {
            const struct st_uniform *u = &p->u[k];
            if (!u->count) continue;
            fprintf(f, "  %s =", u->name);
            for (j = 0; j < u->count; j++) {
                if (u->integer) fprintf(f, " %d", (int)u->v[j]);
                else fprintf(f, " %.4g", (double)u->v[j]);
            }
            fprintf(f, "\n");
        }
        for (k = 0; k < p->na; k++) {
            const struct st_attrib *a = &p->a[k];
            if (!a->seen) continue;
            fprintf(f, "  %s:", a->name);
            for (j = 0; j < a->seen; j++) fprintf(f, " %c %.4g..%.4g", "xyzw"[j], (double)a->lo[j], (double)a->hi[j]);
            fprintf(f, "\n");
        }
    }
    fclose(f);
}

/* ---- the GL calls ---- */

GL_APICALL void GL_APIENTRY glUseProgram(GLuint program)
{
    if (st_on()) st_cur = st_program(program);
    sim_raw_glUseProgram(program);
}

GL_APICALL GLint GL_APIENTRY glGetUniformLocation(GLuint program, const GLchar *name)
{
    GLint location = sim_raw_glGetUniformLocation(program, name);
    if (st_on() && location >= 0 && name) {
        struct st_program *p = st_program(program);
        int i;
        for (i = 0; p && i < p->nu; i++) {
            if (p->u[i].location == location) return location;
        }
        if (p && p->nu < ST_UNIFORMS) {
            struct st_uniform *u = &p->u[p->nu++];
            memset(u, 0, sizeof *u);
            u->location = location;
            snprintf(u->name, sizeof u->name, "%s", name);
        }
    }
    return location;
}

GL_APICALL void GL_APIENTRY glDrawArrays(GLenum mode, GLint first, GLsizei count)
{
    st_draw(count);
    sim_raw_glDrawArrays(mode, first, count);
}

GL_APICALL void GL_APIENTRY glDrawElements(GLenum mode, GLsizei count, GLenum type, const void *indices)
{
    st_draw(count);
    sim_raw_glDrawElements(mode, count, type, indices);
}

GL_APICALL void GL_APIENTRY glActiveTexture(GLenum texture)
{
    st_unit = texture - 0x84C0u /* GL_TEXTURE0 */;
    sim_raw_glActiveTexture(texture);
}

GL_APICALL void GL_APIENTRY glBindTexture(GLenum target, GLuint texture)
{
    if (st_unit < 8u) st_bound[st_unit] = texture;
    sim_raw_glBindTexture(target, texture);
}

GL_APICALL void GL_APIENTRY glTexImage2D(GLenum target, GLint level, GLint internalformat, GLsizei width,
                                         GLsizei height, GLint border, GLenum format, GLenum type,
                                         const void *pixels)
{
    if (st_on() && level == 0 && st_unit < 8u) {
        struct st_texture *t = st_texture(st_bound[st_unit], 1);
        if (t) {
            t->format = format;
            t->w = width;
            t->h = height;
        }
    }
    sim_raw_glTexImage2D(target, level, internalformat, width, height, border, format, type, pixels);
}

GL_APICALL void GL_APIENTRY glCompressedTexImage2D(GLenum target, GLint level, GLenum internalformat,
                                                   GLsizei width, GLsizei height, GLint border,
                                                   GLsizei imageSize, const void *data)
{
    if (st_on() && level == 0 && st_unit < 8u) {
        struct st_texture *t = st_texture(st_bound[st_unit], 1);
        if (t) {
            t->format = internalformat;
            t->w = width;
            t->h = height;
        }
    }
    sim_raw_glCompressedTexImage2D(target, level, internalformat, width, height, border, imageSize, data);
}

GL_APICALL void GL_APIENTRY glEnable(GLenum cap)
{
    if (cap == 0x0BE2 /* GL_BLEND */) st_blend = 1;
    sim_raw_glEnable(cap);
}

GL_APICALL void GL_APIENTRY glDisable(GLenum cap)
{
    if (cap == 0x0BE2) st_blend = 0;
    sim_raw_glDisable(cap);
}

GL_APICALL void GL_APIENTRY glBlendFunc(GLenum sfactor, GLenum dfactor)
{
    st_src = sfactor;
    st_dst = dfactor;
    sim_raw_glBlendFunc(sfactor, dfactor);
}

GL_APICALL void GL_APIENTRY glBlendFuncSeparate(GLenum sfactorRGB, GLenum dfactorRGB, GLenum sfactorAlpha,
                                                GLenum dfactorAlpha)
{
    st_src = sfactorRGB;
    st_dst = dfactorRGB;
    sim_raw_glBlendFuncSeparate(sfactorRGB, dfactorRGB, sfactorAlpha, dfactorAlpha);
}

GL_APICALL void GL_APIENTRY glUniform1f(GLint location, GLfloat v0)
{
    st_set(location, 1, &v0, NULL);
    sim_raw_glUniform1f(location, v0);
}

GL_APICALL void GL_APIENTRY glUniform1i(GLint location, GLint v0)
{
    st_set(location, 1, NULL, &v0);
    sim_raw_glUniform1i(location, v0);
}

GL_APICALL void GL_APIENTRY glUniform1iv(GLint location, GLsizei count, const GLint *value)
{
    if (count > 0 && value) st_set(location, 1, NULL, value);
    sim_raw_glUniform1iv(location, count, value);
}

GL_APICALL void GL_APIENTRY glUniform2f(GLint location, GLfloat v0, GLfloat v1)
{
    GLfloat v[2] = { v0, v1 };
    st_set(location, 2, v, NULL);
    sim_raw_glUniform2f(location, v0, v1);
}

GL_APICALL void GL_APIENTRY glUniform3f(GLint location, GLfloat v0, GLfloat v1, GLfloat v2)
{
    GLfloat v[3] = { v0, v1, v2 };
    st_set(location, 3, v, NULL);
    sim_raw_glUniform3f(location, v0, v1, v2);
}

GL_APICALL void GL_APIENTRY glUniform4f(GLint location, GLfloat v0, GLfloat v1, GLfloat v2, GLfloat v3)
{
    GLfloat v[4] = { v0, v1, v2, v3 };
    st_set(location, 4, v, NULL);
    sim_raw_glUniform4f(location, v0, v1, v2, v3);
}

GL_APICALL void GL_APIENTRY glUniform1fv(GLint location, GLsizei count, const GLfloat *value)
{
    if (count > 0 && value) st_set(location, 1, value, NULL);
    sim_raw_glUniform1fv(location, count, value);
}

GL_APICALL void GL_APIENTRY glUniform2fv(GLint location, GLsizei count, const GLfloat *value)
{
    if (count > 0 && value) st_set(location, 2, value, NULL);
    sim_raw_glUniform2fv(location, count, value);
}

GL_APICALL void GL_APIENTRY glUniform3fv(GLint location, GLsizei count, const GLfloat *value)
{
    if (count > 0 && value) st_set(location, 3, value, NULL);
    sim_raw_glUniform3fv(location, count, value);
}

GL_APICALL void GL_APIENTRY glUniform4fv(GLint location, GLsizei count, const GLfloat *value)
{
    if (count > 0 && value) st_set(location, 4, value, NULL);
    sim_raw_glUniform4fv(location, count, value);
}

GL_APICALL void GL_APIENTRY glUniformMatrix4fv(GLint location, GLsizei count, GLboolean transpose,
                                               const GLfloat *value)
{
    if (count > 0 && value) st_set(location, 16, value, NULL);
    sim_raw_glUniformMatrix4fv(location, count, transpose, value);
}

GL_APICALL void GL_APIENTRY glBindBuffer(GLenum target, GLuint buffer)
{
    if (target == 0x8892 /* GL_ARRAY_BUFFER */) st_array_buffer = buffer;
    sim_raw_glBindBuffer(target, buffer);
}

GL_APICALL void GL_APIENTRY glBufferData(GLenum target, GLsizeiptr size, const void *data, GLenum usage)
{
    if (st_on() && target == 0x8892 && st_array_buffer) {
        struct st_buffer *b = st_buffer(st_array_buffer, 1);
        if (b) {
            free(b->data);
            st_buf_total -= b->size;
            b->data = NULL;
            b->size = 0;
            if (size > 0 && size <= ST_BUFFER_MAX && st_buf_total + (size_t)size <= ST_BUFFER_TOTAL &&
                (b->data = calloc(1, (size_t)size))) {
                b->size = (size_t)size;
                st_buf_total += b->size;
                if (data) memcpy(b->data, data, (size_t)size);
            }
        }
    }
    sim_raw_glBufferData(target, size, data, usage);
}

GL_APICALL void GL_APIENTRY glBufferSubData(GLenum target, GLintptr offset, GLsizeiptr size, const void *data)
{
    if (st_on() && target == 0x8892 && st_array_buffer && data && offset >= 0 && size > 0) {
        struct st_buffer *b = st_buffer(st_array_buffer, 0);
        if (b && b->data && (size_t)offset + (size_t)size <= b->size) memcpy(b->data + offset, data, (size_t)size);
    }
    sim_raw_glBufferSubData(target, offset, size, data);
}

GL_APICALL void GL_APIENTRY glVertexAttribPointer(GLuint index, GLint size, GLenum type, GLboolean normalized,
                                                  GLsizei stride, const void *pointer)
{
    if (index < 16) {
        st_ptr[index].buffer = st_array_buffer;
        st_ptr[index].size = size;
        st_ptr[index].type = type;
        st_ptr[index].stride = stride;
        st_ptr[index].offset = (uintptr_t)pointer;
    }
    sim_raw_glVertexAttribPointer(index, size, type, normalized, stride, pointer);
}

GL_APICALL GLint GL_APIENTRY glGetAttribLocation(GLuint program, const GLchar *name)
{
    GLint index = sim_raw_glGetAttribLocation(program, name);
    if (st_on()) st_attrib_name(program, index, name);
    return index;
}

GL_APICALL void GL_APIENTRY glBindAttribLocation(GLuint program, GLuint index, const GLchar *name)
{
    if (st_on()) st_attrib_name(program, (GLint)index, name);
    sim_raw_glBindAttribLocation(program, index, name);
}
