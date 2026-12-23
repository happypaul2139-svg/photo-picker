#import <Foundation/Foundation.h>
#import <ImageCaptureCore/ImageCaptureCore.h>
#import <math.h>

static void emit(NSDictionary *msg) {
    NSData *d=[NSJSONSerialization dataWithJSONObject:msg options:0 error:nil];
    fwrite(d.bytes,1,d.length,stdout); putchar('\n'); fflush(stdout);
}
static void fail(NSString *why){ emit(@{@"error":why}); exit(1); }

@interface Reader:NSObject<ICDeviceBrowserDelegate,ICCameraDeviceDelegate>
@property(strong) ICDeviceBrowser *browser;
@property(strong) ICCameraDevice *camera;
@property(strong) NSMutableArray *files;
@end

@implementation Reader
- (void)deviceBrowser:(ICDeviceBrowser*)b didAddDevice:(ICDevice*)d moreComing:(BOOL)more {
    if (![d isKindOfClass:ICCameraDevice.class] || d.usbVendorID!=0x05ac) return;
    if (_camera && _camera!=d) fail(@"multiple");
    _camera=(ICCameraDevice*)d;
    _camera.delegate=self;
    [_camera requestOpenSession];
}
- (void)deviceBrowser:(ICDeviceBrowser*)b didRemoveDevice:(ICDevice*)d moreGoing:(BOOL)more {
    if (d==_camera) fail(@"disconnect");
}
- (void)device:(ICDevice*)d didOpenSessionWithError:(NSError*)e { if(e)fail(@"trust"); }
- (void)device:(ICDevice*)d didCloseSessionWithError:(NSError*)e { fail(@"disconnect"); }
- (void)didRemoveDevice:(ICDevice*)d { fail(@"disconnect"); }
- (void)cameraDevice:(ICCameraDevice*)c didAddItems:(NSArray*)items {}
- (void)cameraDevice:(ICCameraDevice*)c didRemoveItems:(NSArray*)items {}
- (void)cameraDevice:(ICCameraDevice*)c didRenameItems:(NSArray*)items {}
- (void)cameraDevice:(ICCameraDevice*)c didReceiveThumbnail:(CGImageRef)i forItem:(ICCameraItem*)item error:(NSError*)e {}
- (void)cameraDevice:(ICCameraDevice*)c didReceiveMetadata:(NSDictionary*)m forItem:(ICCameraItem*)item error:(NSError*)e {}
- (void)cameraDeviceDidChangeCapability:(ICCameraDevice*)c {}
- (void)cameraDevice:(ICCameraDevice*)c didReceivePTPEvent:(NSData*)data {}
- (void)cameraDeviceDidRemoveAccessRestriction:(ICDevice*)d {}
- (void)cameraDeviceDidEnableAccessRestriction:(ICDevice*)d { if(_files)fail(@"trust"); }
- (BOOL)cameraDevice:(ICCameraDevice*)c shouldGetThumbnailOfItem:(ICCameraItem*)i {return NO;}
- (BOOL)cameraDevice:(ICCameraDevice*)c shouldGetMetadataOfItem:(ICCameraItem*)i {return NO;}
- (void)deviceDidBecomeReadyWithCompleteContentCatalog:(ICCameraDevice*)c {
    if (_files) return;
    if (c.locked || c.accessRestrictedAppleDevice) fail(@"trust");
    _files=[NSMutableArray array];
    NSMutableArray *rows=[NSMutableArray array];
    for (ICCameraItem *item in c.mediaFiles) {
        if (![item isKindOfClass:ICCameraFile.class])continue;
        ICCameraFile *f=(ICCameraFile*)item;
        NSString *name=f.name?:f.originalFilename;
        if (!name.length)continue;
        NSDate *dt=f.exifCreationDate?:f.fileCreationDate?:f.fileModificationDate;
        [rows addObject:@{@"index":@(_files.count),@"name":name,@"folder":f.parentFolder.name?:@"",
                          @"size":@(f.fileSize),@"date":@(dt.timeIntervalSince1970)}];
        [_files addObject:f];
    }
    emit(@{@"device":c.UUIDString?:c.name?:@"Apple",@"items":rows});
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
        char *line=NULL; size_t n=0;
        while(getline(&line,&n,stdin)>0) @autoreleasepool {
            NSData *data=[NSData dataWithBytes:line length:strlen(line)];
            NSDictionary *req=[NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
            dispatch_async(dispatch_get_main_queue(),^{
                if ([req[@"op"] isEqualToString:@"meta"]) [self readMeta:req];
                else [self read:req];
            });
        }
        free(line); exit(0);
    });
}
- (void)readMeta:(NSDictionary*)req {
    NSUInteger i=[req[@"index"] unsignedIntegerValue];
    if (i>=_files.count) fail(@"invalid");
    ICCameraFile *f=_files[i];
    __block BOOL replied=NO;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,8*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        if (!replied) {
            replied=YES;
            emit(@{@"meta":@{}});
        }
    });
    [f requestMetadataDictionaryWithOptions:nil completion:^(NSDictionary *m,NSError *err){
        dispatch_async(dispatch_get_main_queue(),^{
            if (replied) return;
            replied=YES;
            NSMutableDictionary *out=[NSMutableDictionary dictionary];
            if (m && [m isKindOfClass:NSDictionary.class]) {
                NSDictionary *gps=m[@"{GPS}"];
                if ([gps isKindOfClass:NSDictionary.class] && gps[@"Latitude"] && gps[@"Longitude"]) {
                    double lat=fabs([gps[@"Latitude"] doubleValue]);
                    double lon=fabs([gps[@"Longitude"] doubleValue]);
                    NSString *latRef=[gps[@"LatitudeRef"] isKindOfClass:NSString.class]?gps[@"LatitudeRef"]:@"N";
                    NSString *lonRef=[gps[@"LongitudeRef"] isKindOfClass:NSString.class]?gps[@"LongitudeRef"]:@"E";
                    if ([[latRef uppercaseString] hasPrefix:@"S"]) lat=-lat;
                    if ([[lonRef uppercaseString] hasPrefix:@"W"]) lon=-lon;
                    if (isfinite(lat) && isfinite(lon) && (lat!=0.0 || lon!=0.0)) {
                        out[@"lat"]=@(lat);
                        out[@"lon"]=@(lon);
                    }
                }
                NSDictionary *tiff=m[@"{TIFF}"];
                if ([tiff isKindOfClass:NSDictionary.class]) {
                    if ([tiff[@"Make"] isKindOfClass:NSString.class]) out[@"make"]=tiff[@"Make"];
                    if ([tiff[@"Model"] isKindOfClass:NSString.class]) out[@"model"]=tiff[@"Model"];
                    if ([tiff[@"Software"] isKindOfClass:NSString.class]) out[@"software"]=tiff[@"Software"];
                }
                NSDictionary *exif=m[@"{Exif}"];
                if ([exif isKindOfClass:NSDictionary.class]) {
                    if ([exif[@"DateTimeOriginal"] isKindOfClass:NSString.class]) out[@"dt"]=exif[@"DateTimeOriginal"];
                    if ([exif[@"SubsecTimeOriginal"] isKindOfClass:NSString.class]) out[@"subsec"]=exif[@"SubsecTimeOriginal"];
                    if ([exif[@"UserComment"] isKindOfClass:NSString.class]) out[@"comment"]=exif[@"UserComment"];
                    BOOL shoot=(exif[@"ExposureTime"]||exif[@"FNumber"]||exif[@"ISOSpeedRatings"]||
                                exif[@"FocalLength"]||exif[@"LensModel"]||exif[@"ShutterSpeedValue"]||exif[@"ApertureValue"]);
                    if (shoot) out[@"shoot"]=@YES;
                }
                if ([m[@"PixelWidth"] isKindOfClass:NSNumber.class]) out[@"w"]=m[@"PixelWidth"];
                if ([m[@"PixelHeight"] isKindOfClass:NSNumber.class]) out[@"h"]=m[@"PixelHeight"];
            }
            if (!out[@"w"] && f.width>0) out[@"w"]=@(f.width);
            if (!out[@"h"] && f.height>0) out[@"h"]=@(f.height);
            emit(@{@"meta":out});
        });
    }];
}
- (void)read:(NSDictionary*)req {
    NSUInteger i=[req[@"index"] unsignedIntegerValue];
    if (i>=_files.count || !req[@"dir"]) fail(@"invalid");
    ICCameraFile *f=_files[i];
    NSURL *dir=[NSURL fileURLWithPath:req[@"dir"] isDirectory:YES];
    NSDictionary *opts=@{ICDownloadsDirectoryURL:dir,ICSaveAsFilename:@"photo",ICDownloadSidecarFiles:@NO};
    [f requestDownloadWithOptions:opts completion:^(NSString *name,NSError *err){
        if(err|| !name.length) emit(@{@"error":@"read"});
        else emit(@{@"file":name.lastPathComponent});
    }];
}
@end
int main(void) {
    @autoreleasepool {
        Reader *r=[Reader new];
        r.browser=[ICDeviceBrowser new];r.browser.delegate=r;
        [r.browser start];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC),dispatch_get_main_queue(),^{
            if(!r.camera)fail(@"missing");
            if(r.camera.locked||r.camera.accessRestrictedAppleDevice)fail(@"trust");
        });
        [[NSRunLoop mainRunLoop] run];
    }
    return 0;
}
