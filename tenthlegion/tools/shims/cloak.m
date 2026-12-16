// SPDX-License-Identifier: MIT
// Loaded into Playwright's WebKit (core/screen.py): `--headless` there still makes real windows, so every window is born
// fully transparent and click-through and stays so. Pages render and screenshot as before; nothing shows on the screen.
#import <AppKit/AppKit.h>
#import <objc/runtime.h>

static id (*init4)(id, SEL, NSRect, NSWindowStyleMask, NSBackingStoreType, BOOL);
static void (*setAlpha)(id, SEL, CGFloat);

static id cloakedInit(id self, SEL cmd, NSRect r, NSWindowStyleMask s, NSBackingStoreType b, BOOL d) {
    id w = init4(self, cmd, r, s, b, d);
    setAlpha(w, @selector(setAlphaValue:), 0);
    [w setIgnoresMouseEvents:YES];
    return w;
}

static void cloakedAlpha(id self, SEL cmd, CGFloat a) { setAlpha(self, cmd, 0); }

__attribute__((constructor)) static void cloak(void) {
    unsetenv("DYLD_INSERT_LIBRARIES");   // only this program, not what it starts
    Class w = [NSWindow class];
    init4 = (void *)method_setImplementation(class_getInstanceMethod(w, @selector(initWithContentRect:styleMask:backing:defer:)), (IMP)cloakedInit);
    setAlpha = (void *)method_setImplementation(class_getInstanceMethod(w, @selector(setAlphaValue:)), (IMP)cloakedAlpha);
}
