#include <stdint.h>
#include <stddef.h>

extern void * volatile   got_printf;
extern void * volatile   saved_printf;
extern int   plt_pthread_create(uint64_t *tid, void *attr, void *(*fn)(void *), void *arg);
extern int   plt_pthread_detach(uint64_t tid);
extern int   plt_usleep(uint32_t usec);
extern int   plt_pvc_mem_open(int flags);
extern void *plt_pvc_mmap(uint64_t phys, uint64_t size, int prot, int flags, int fd);

extern void  orig_open_cb(int conn_id, int status, int client_if, const uint8_t *bda);
extern void  orig_close_cb(int conn_id, int status, int client_if, const uint8_t *bda);

extern void * volatile   g_gattc_if_ptr;
extern volatile int32_t  g_client_if;

/* 4 consecutive 32-bit slots at 0x42BF00: [0]=started, [1]=lamp_conn_id, [2]=ce81_handle, [3]=open_diag */
extern volatile int32_t  g_started_flag[4];

/* Shared physical DDR mailbox: PA 0x40169F100 <-> RTOS VA 0x10169F100 (unused tail of slram0) */
typedef struct {
    volatile uint32_t magic;        /* +0x00: 0x5339464C ("S9FL") */
    volatile uint32_t state;        /* +0x04: 1=wait_bt 2=conn 3=disc 4=ready 5=flash */
    volatile uint32_t conn_id;      /* +0x08: live lamp conn_id */
    volatile uint32_t trigger_seq;  /* +0x0C: RTOS increments to trigger flash */
    volatile uint32_t done_seq;     /* +0x10: Linux increments after E2 write */
    volatile uint32_t bright_pct;   /* +0x14: 15..100 (default 100) */
    volatile uint32_t pulse_ms;     /* +0x18: 60..2000 (default 200) */
    volatile uint32_t heartbeat;    /* +0x1C: hi16=ce81_handle, lo16=ticks */
} s9_mbox_t;

static const uint8_t MAC_E1[16] = {
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, /* patched at load time by hotpatch_live_bt.py --mac */
    0xFE, 0xEF, 0xFE, 0xE1, 0x00, 0x04, 0x00, 0x64, 0x01, 0x00
};

__attribute__((noinline))
static void msleep(uint32_t ms) {
    plt_usleep(ms * 1000U);
}

void s9_open_cb(int conn_id, int status, int client_if, const uint8_t *bda) {
    if (status == 0 &&
        *(const uint32_t *)bda == 0x00000000U /* patched by --mac */ &&
        *(const uint16_t *)(bda + 4) == 0x0000U /* patched by --mac */) {
        g_started_flag[1] = conn_id;
    }
    orig_open_cb(conn_id, status, client_if, bda);
}

void s9_close_cb(int conn_id, int status, int client_if, const uint8_t *bda) {
    volatile int32_t *st = g_started_flag;
    if (conn_id == st[1]) {
        st[1] = -1;
        st[2] = 0;
    }
    orig_close_cb(conn_id, status, client_if, bda);
}

void s9_get_gatt_db_cb(int conn_id, const uint8_t *db, int count) {
    volatile int32_t *st = g_started_flag;
    st[3] = (count << 8) | ((st[3] + 1) & 0xFF);
    if (conn_id != st[1]) return;
    for (int i = 0; i < count; i++, db += 32) {
        uint16_t u = *(const uint16_t *)(db + 14);
        if (*(const uint32_t *)(db + 0x14) == 2 && (u == 0xCE81U || u == 0x81CEU)) {
            st[2] = *(const uint16_t *)(db + 0x18);
            break;
        }
    }
}

typedef int (*fn_scan_t)(int);
typedef int (*fn_connect_t)(int, const uint8_t *, int, int);
typedef int (*fn_search_t)(int, void *);
typedef int (*fn_get_db_t)(int);
typedef int (*fn_write_t)(int, uint16_t, int, int, int, const uint8_t *);

static void *s9_flash_thread(void *arg) {
    (void)arg;
    volatile int32_t *st = g_started_flag;
    st[1] = -1;
    st[2] = 0;

    int fd = plt_pvc_mem_open(2);
    if (fd < 0) return NULL;
    uint8_t *page = (uint8_t *)plt_pvc_mmap(0x40169F000ULL, 0x1000ULL, 3, 1, fd);
    if ((intptr_t)page == -1 || !page) return NULL;

    s9_mbox_t *mb = (s9_mbox_t *)(page + 0x100);
    mb->magic = 0x5339464CU;
    mb->state = 1;
    mb->bright_pct = 100;
    mb->pulse_ms = 200;
    mb->done_seq = mb->trigger_seq;

    uint32_t hb = 0, ticks = 0;
    void **gif;
    int32_t cif;
    while (!(gif = (void **)g_gattc_if_ptr) || (cif = g_client_if) < 0) {
        mb->heartbeat = ++hb;
        msleep(500);
    }

    uint8_t e2[12] = { 0xFE, 0xEF, 0xFE, 0xE2, 0x00, 0x06, 0x01, 0x64, 0xC8, 0x00, 0x00, 0x00 };

    for (;;) {
        int32_t cid = st[1];
        mb->conn_id = (uint32_t)cid;
        if (cid < 0) {
            mb->state = 2;
            st[2] = 0;
            /* Scan 1.5s first so Fluoride BTM records lamp addr_type before BTA_GATTC_Open! */
            ((fn_scan_t)gif[2])(1);
            msleep(1500);
            ((fn_scan_t)gif[2])(0);
            ((fn_connect_t)gif[3])(cif, MAC_E1, 1, 2);
            for (int w = 0; w < 50 && (cid = st[1]) < 0; w++) msleep(100);
            if (cid < 0) {
                mb->heartbeat = ++hb;
                msleep(1500);
                continue;
            }
            mb->conn_id = (uint32_t)cid;
            mb->state = 3;
            ((fn_search_t)gif[7])(cid, NULL);
            msleep(1500);
            for (int w = 0; w < 15 && !st[2]; w++) {
                ((fn_get_db_t)gif[34])(cid);
                msleep(1000);
            }
            if (st[2]) {
                ((fn_write_t)gif[9])(cid, (uint16_t)st[2], 1, 10, 0, MAC_E1 + 6);
                mb->state = 4;
            }
        }

        uint32_t h = (uint32_t)st[2];
        if (cid >= 0 && h) {
            uint32_t tseq = mb->trigger_seq;
            if (tseq != mb->done_seq) {
                mb->state = 5;
                uint32_t pm = mb->pulse_ms;
                e2[7] = (uint8_t)mb->bright_pct;
                e2[8] = (uint8_t)pm;
                e2[9] = (uint8_t)(pm >> 8);
                ((fn_write_t)gif[9])(cid, (uint16_t)h, 1, 12, 0, e2);
                mb->done_seq = tseq;
                mb->state = 4;
            }
        }

        mb->heartbeat = ((uint32_t)st[3] << 16) | (uint32_t)(st[2] & 0xFFFF);
        msleep(2);
    }
    return NULL;
}

__attribute__((section(".text.entry")))
int s9_flash_spawn(void) {
    /* 1-shot GOT hook: immediately restore libc printf@got.plt, spawn thread once */
    got_printf = saved_printf;
    if (!g_started_flag[0]) {
        g_started_flag[0] = 1;
        uint64_t tid = 0;
        if (plt_pthread_create(&tid, NULL, s9_flash_thread, NULL) == 0) {
            plt_pthread_detach(tid);
        }
    }
    return 0;
}
