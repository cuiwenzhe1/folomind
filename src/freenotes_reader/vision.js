// Local Vision only. Accept a private, generated PNG from contents_ocr.py.
ObjC.import("Foundation")
ObjC.import("Vision")
function run(argv) {
    const handler = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[0]), $({}))
    const request = $.VNRecognizeTextRequest.alloc.init
    request.recognitionLevel = 0
    request.recognitionLanguages = $(["zh-Hans","en-US"])
    request.usesLanguageCorrection = false
    const error = Ref()
    if (!handler.performRequestsError($([request]), error)) throw Error("vision")
    const result = request.results
    const output = []
    for (let i=0; i<result.count && i<500; i++) {
        const item = result.objectAtIndex(i)
        const box = item.boundingBox
        const top = item.topCandidates(1)
        if (top.count) output.push([box.origin.x,box.origin.y,box.size.height,ObjC.unwrap(top.firstObject.string).slice(0,240),box.size.width])
    }
    return JSON.stringify(output)
}
