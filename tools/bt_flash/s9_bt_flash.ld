PROVIDE(got_printf         = 0x4291F8);
PROVIDE(plt_pthread_create = 0x4016B0);
PROVIDE(plt_pthread_detach = 0x4015A0);
PROVIDE(plt_usleep         = 0x4016C0);
PROVIDE(plt_pvc_mem_open   = 0x401680);
PROVIDE(plt_pvc_mmap       = 0x4016F0);

PROVIDE(orig_open_cb       = 0x40F5F8);
PROVIDE(orig_close_cb      = 0x40F70C);

PROVIDE(g_gattc_if_ptr     = 0x42B3A0);
PROVIDE(g_client_if        = 0x42A9BC);

/* Unused tail of RW BSS page (0x42BCC0..0x42BFFF) */
PROVIDE(g_started_flag     = 0x42BF00);
PROVIDE(saved_printf       = 0x42BF10);

SECTIONS {
    . = 0x4027E0;
    .text : {
        *(.text.entry)
        *(.text*)
        *(.rodata*)
    }
    /DISCARD/ : {
        *(.comment)
        *(.note*)
        *(.eh_frame*)
    }
}
