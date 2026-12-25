// SPDX-License-Identifier: MIT
// carimages FILE.car OUTDIR: every rendition of a compiled asset catalog, pictures written as PNG, one JSON line each.
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>
#import <CoreGraphics/CoreGraphics.h>
#import <dlfcn.h>

@interface NSObject (CoreUIReader)
- (instancetype)initWithURL:(NSURL *)url error:(NSError **)error;
- (id)_themeStore;
- (id)themeStore;
- (NSArray *)allAssetKeys;
- (const void *)keyList;
- (id)renditionWithKey:(const void *)key;
- (CGImageRef)unslicedImage;
- (NSData *)data;
- (NSString *)name;
@end

int main(int argc, const char **argv) {
  @autoreleasepool {
    if (argc < 3) return 2;
    dlopen("/System/Library/PrivateFrameworks/CoreUI.framework/CoreUI", RTLD_NOW);
    NSError *error = nil;
    id catalog = [[NSClassFromString(@"CUICatalog") alloc] initWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&error];
    id store = [catalog respondsToSelector:@selector(_themeStore)] ? [catalog _themeStore] : nil;
    NSArray *keys = [[store respondsToSelector:@selector(themeStore)] ? [store themeStore] : store allAssetKeys];
    if (!keys.count) { fprintf(stderr, "no renditions read: %s\n", error.localizedDescription.UTF8String ?: ""); return 1; }
    int n = 0;
    for (id key in keys) {
      id r = [store renditionWithKey:[key keyList]];
      NSMutableDictionary *row = [@{@"name": [r name] ?: @"", @"kind": r ? NSStringFromClass([r class]) : @"none"} mutableCopy];
      CGImageRef image = [r respondsToSelector:@selector(unslicedImage)] ? [r unslicedImage] : NULL;
      NSString *file = [NSString stringWithFormat:@"%s/r-%d.png", argv[2], ++n];
      if (image) {
        CGImageDestinationRef to = CGImageDestinationCreateWithURL((__bridge CFURLRef)[NSURL fileURLWithPath:file], CFSTR("public.png"), 1, NULL);
        CGImageDestinationAddImage(to, image, NULL);
        if (CGImageDestinationFinalize(to)) row[@"file"] = file;
        CFRelease(to);
      } else if ([r respondsToSelector:@selector(data)] && [r data]) {
        file = [file stringByAppendingPathExtension:@"data"];
        if ([[r data] writeToFile:file atomically:YES]) row[@"file"] = file;
      }
      puts([[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:row options:0 error:nil] encoding:NSUTF8StringEncoding].UTF8String);
    }
  }
  return 0;
}
