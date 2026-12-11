/* Decodes a JPEG XL file with libjxl in several ways and prints a verdict.
 *
 *   jxl_decode FILE
 *
 * The verdict, the first line on stdout, comes from the main pass:
 *   ok WxH frames=N hash=XXXXXXXXXXXXXXXX
 *   error <stage>
 * The hash is FNV-1a over the coalesced pixels (RGBA, 16-bit) of every
 * frame, followed by every extra channel; it is meant for comparing runs of
 * the same build, not across decoders.
 *
 * Further passes (non-coalesced frames, 8-bit output, progressive flushes,
 * boxes, JPEG reconstruction, other output formats and color profiles) only
 * exist to reach more decoder code; their outcomes are printed on later
 * lines prefixed with "#".
 */
#include <jxl/cms.h>
#include <jxl/decode.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t fnv(uint64_t h, const void *p, size_t n) {
  const uint8_t *b = p;
  for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 0x100000001b3ULL;
  return h;
}

typedef struct {
  int coalesce;
  int uint8;
  int progressive;
  int boxes;
  int jpeg;
  /* 0: buffers in the requested format; 1: float RGB through a callback,
   * linear sRGB via the CMS, tone mapping; 2: big-endian 12-bit in 16-bit
   * samples, aligned rows, Rec.2100 PQ via the CMS, spot colors not
   * rendered. */
  int output;
} Mode;

static void out_callback(void *opaque, size_t x, size_t y, size_t n, const void *pixels) {
  uint64_t *h = opaque;
  *h = fnv(*h, &x, sizeof x);
  *h = fnv(*h, &y, sizeof y);
  *h = fnv(*h, pixels, n * 3 * sizeof(float));
}

static void set_output_profile(JxlDecoder *dec, int gray, int pq) {
  JxlColorEncoding ce;
  memset(&ce, 0, sizeof ce);
  ce.color_space = gray ? JXL_COLOR_SPACE_GRAY : JXL_COLOR_SPACE_RGB;
  ce.white_point = JXL_WHITE_POINT_D65;
  ce.primaries = pq ? JXL_PRIMARIES_2100 : JXL_PRIMARIES_SRGB;
  ce.transfer_function = pq ? JXL_TRANSFER_FUNCTION_PQ : JXL_TRANSFER_FUNCTION_LINEAR;
  ce.rendering_intent = JXL_RENDERING_INTENT_RELATIVE;
  JxlDecoderSetOutputColorProfile(dec, &ce, NULL, 0);
}

typedef struct {
  const char *error;
  uint32_t xsize, ysize;
  int frames;
  uint64_t hash;
} Result;

static Result run(const uint8_t *data, size_t size, Mode m) {
  Result res = {NULL, 0, 0, 0, 0xcbf29ce484222325ULL};
  JxlDecoder *dec = JxlDecoderCreate(NULL);
  int events = JXL_DEC_BASIC_INFO | JXL_DEC_COLOR_ENCODING | JXL_DEC_FRAME |
               JXL_DEC_FULL_IMAGE | JXL_DEC_PREVIEW_IMAGE;
  if (m.boxes) events |= JXL_DEC_BOX;
  if (m.jpeg) events |= JXL_DEC_JPEG_RECONSTRUCTION;
  if (m.progressive) events |= JXL_DEC_FRAME_PROGRESSION;
  if (JxlDecoderSubscribeEvents(dec, events) != JXL_DEC_SUCCESS) {
    res.error = "subscribe";
    goto done;
  }
  JxlDecoderSetCoalescing(dec, m.coalesce ? JXL_TRUE : JXL_FALSE);
  if (m.boxes) JxlDecoderSetDecompressBoxes(dec, JXL_TRUE);
  if (m.progressive) JxlDecoderSetProgressiveDetail(dec, kPasses);
  if (m.output) {
    JxlDecoderSetCms(dec, *JxlGetDefaultCms());
    /* Read with the headers, so it must be set before decoding starts. */
    JxlDecoderSetDesiredIntensityTarget(dec, m.output == 1 ? 80.f : 1000.f);
  }
  if (m.output == 1) {
    JxlDecoderSetKeepOrientation(dec, JXL_TRUE);
    JxlDecoderSetUnpremultiplyAlpha(dec, JXL_TRUE);
  }
  if (m.output == 2) JxlDecoderSetRenderSpotcolors(dec, JXL_FALSE);
  JxlDecoderSetInput(dec, data, size);
  JxlDecoderCloseInput(dec);

  JxlBasicInfo info;
  memset(&info, 0, sizeof info);
  JxlPixelFormat fmt = {4, m.uint8 ? JXL_TYPE_UINT8 : JXL_TYPE_UINT16, JXL_NATIVE_ENDIAN, 0};
  JxlPixelFormat ecfmt = {1, m.uint8 ? JXL_TYPE_UINT8 : JXL_TYPE_UINT16, JXL_NATIVE_ENDIAN, 0};
  if (m.output == 1) {
    JxlPixelFormat f1 = {3, JXL_TYPE_FLOAT, JXL_LITTLE_ENDIAN, 0};
    JxlPixelFormat e1 = {1, JXL_TYPE_FLOAT16, JXL_NATIVE_ENDIAN, 0};
    fmt = f1;
    ecfmt = e1;
  } else if (m.output == 2) {
    JxlPixelFormat f2 = {4, JXL_TYPE_UINT16, JXL_BIG_ENDIAN, 64};
    fmt = f2;
  }
  uint8_t *pix = NULL, *prev = NULL, *jpeg = NULL, *box = NULL;
  uint8_t **ec = NULL;
  size_t pixsize = 0, ecsize = 0, jpegcap = 0, boxcap = 0;
  uint32_t fx = 0, fy = 0;
  for (;;) {
    JxlDecoderStatus st = JxlDecoderProcessInput(dec);
    switch (st) {
      case JXL_DEC_ERROR:
        res.error = res.xsize ? "decode" : "header";
        goto done_bufs;
      case JXL_DEC_NEED_MORE_INPUT:
        res.error = "truncated";
        goto done_bufs;
      case JXL_DEC_SUCCESS:
        goto done_bufs;
      case JXL_DEC_BASIC_INFO:
        if (JxlDecoderGetBasicInfo(dec, &info) != JXL_DEC_SUCCESS) {
          res.error = "basic-info";
          goto done_bufs;
        }
        res.xsize = info.xsize;
        res.ysize = info.ysize;
        if ((uint64_t)info.xsize * info.ysize > (1u << 26)) {
          res.error = "too-large-for-harness";
          goto done_bufs;
        }
        ec = calloc(info.num_extra_channels + 1, sizeof *ec);
        /* Gray output (with alpha) only exists for gray images. */
        if (m.output == 2 && info.num_color_channels == 1) fmt.num_channels = 2;
        break;
      case JXL_DEC_COLOR_ENCODING: {
        JxlColorEncoding ce;
        size_t icc = 0;
        JxlDecoderGetColorAsEncodedProfile(dec, JXL_COLOR_PROFILE_TARGET_ORIGINAL, &ce);
        JxlDecoderGetColorAsEncodedProfile(dec, JXL_COLOR_PROFILE_TARGET_DATA, &ce);
        if (JxlDecoderGetICCProfileSize(dec, JXL_COLOR_PROFILE_TARGET_ORIGINAL, &icc) == JXL_DEC_SUCCESS && icc) {
          uint8_t *p = malloc(icc);
          JxlDecoderGetColorAsICCProfile(dec, JXL_COLOR_PROFILE_TARGET_ORIGINAL, p, icc);
          free(p);
        }
        if (JxlDecoderGetICCProfileSize(dec, JXL_COLOR_PROFILE_TARGET_DATA, &icc) == JXL_DEC_SUCCESS && icc) {
          uint8_t *p = malloc(icc);
          JxlDecoderGetColorAsICCProfile(dec, JXL_COLOR_PROFILE_TARGET_DATA, p, icc);
          free(p);
        }
        if (m.output) set_output_profile(dec, info.num_color_channels == 1, m.output == 2);
        break;
      }
      case JXL_DEC_NEED_PREVIEW_OUT_BUFFER: {
        size_t n;
        if (JxlDecoderPreviewOutBufferSize(dec, &fmt, &n) != JXL_DEC_SUCCESS) {
          res.error = "preview-size";
          goto done_bufs;
        }
        free(prev);
        prev = malloc(n);
        JxlDecoderSetPreviewOutBuffer(dec, &fmt, prev, n);
        break;
      }
      case JXL_DEC_PREVIEW_IMAGE:
        break;
      case JXL_DEC_FRAME: {
        JxlFrameHeader fh;
        if (JxlDecoderGetFrameHeader(dec, &fh) == JXL_DEC_SUCCESS) {
          fx = m.coalesce ? info.xsize : fh.layer_info.xsize;
          fy = m.coalesce ? info.ysize : fh.layer_info.ysize;
          if (fh.name_length) {
            char name[1100];
            JxlDecoderGetFrameName(dec, name, sizeof name);
          }
          for (uint32_t i = 0; i < info.num_color_channels + info.num_extra_channels; i++) {
            JxlBlendInfo bi;
            JxlDecoderGetExtraChannelBlendInfo(dec, i, &bi);
          }
        }
        break;
      }
      case JXL_DEC_NEED_IMAGE_OUT_BUFFER: {
        size_t n;
        if (JxlDecoderImageOutBufferSize(dec, &fmt, &n) != JXL_DEC_SUCCESS) {
          res.error = "image-size";
          goto done_bufs;
        }
        if (n > pixsize) {
          free(pix);
          pix = calloc(1, n);
          pixsize = n;
        }
        if (m.output == 1) {
          JxlDecoderSetImageOutCallback(dec, &fmt, out_callback, &res.hash);
        } else {
          JxlDecoderSetImageOutBuffer(dec, &fmt, pix, n);
        }
        if (m.output == 2) {
          JxlBitDepth bd = {JXL_BIT_DEPTH_CUSTOM, 12, 0};
          JxlDecoderSetImageOutBitDepth(dec, &bd);
        }
        for (uint32_t i = 0; i < info.num_extra_channels; i++) {
          size_t en;
          JxlExtraChannelInfo ei;
          JxlDecoderGetExtraChannelInfo(dec, i, &ei);
          if (ei.name_length) {
            char name[1100];
            JxlDecoderGetExtraChannelName(dec, i, name, sizeof name);
          }
          if (JxlDecoderExtraChannelBufferSize(dec, &ecfmt, &en, i) != JXL_DEC_SUCCESS) continue;
          if (en > ecsize) {
            for (uint32_t j = 0; j < info.num_extra_channels; j++) {
              free(ec[j]);
              ec[j] = NULL;
            }
            ecsize = en;
          }
          if (!ec[i]) ec[i] = calloc(1, ecsize);
          JxlDecoderSetExtraChannelBuffer(dec, &ecfmt, ec[i], en, i);
        }
        break;
      }
      case JXL_DEC_FRAME_PROGRESSION:
        JxlDecoderFlushImage(dec);
        break;
      case JXL_DEC_FULL_IMAGE: {
        size_t n;
        res.frames++;
        if (JxlDecoderImageOutBufferSize(dec, &fmt, &n) == JXL_DEC_SUCCESS && n <= pixsize) res.hash = fnv(res.hash, pix, n);
        for (uint32_t i = 0; i < info.num_extra_channels; i++) {
          size_t en;
          if (ec[i] && JxlDecoderExtraChannelBufferSize(dec, &ecfmt, &en, i) == JXL_DEC_SUCCESS && en <= ecsize)
            res.hash = fnv(res.hash, ec[i], en);
        }
        (void)fx;
        (void)fy;
        break;
      }
      case JXL_DEC_JPEG_RECONSTRUCTION:
        jpegcap = 1 << 20;
        free(jpeg);
        jpeg = malloc(jpegcap);
        JxlDecoderSetJPEGBuffer(dec, jpeg, jpegcap);
        break;
      case JXL_DEC_JPEG_NEED_MORE_OUTPUT: {
        size_t left = JxlDecoderReleaseJPEGBuffer(dec);
        size_t used = jpegcap - left;
        jpeg = realloc(jpeg, jpegcap * 2);
        JxlDecoderSetJPEGBuffer(dec, jpeg + used, jpegcap * 2 - used);
        jpegcap *= 2;
        break;
      }
      case JXL_DEC_BOX: {
        JxlBoxType type;
        uint64_t bsize;
        JxlDecoderReleaseBoxBuffer(dec);
        JxlDecoderGetBoxType(dec, type, JXL_TRUE);
        JxlDecoderGetBoxType(dec, type, JXL_FALSE);
        JxlDecoderGetBoxSizeRaw(dec, &bsize);
        JxlDecoderGetBoxSizeContents(dec, &bsize);
        boxcap = 1 << 16;
        free(box);
        box = malloc(boxcap);
        JxlDecoderSetBoxBuffer(dec, box, boxcap);
        break;
      }
      case JXL_DEC_BOX_NEED_MORE_OUTPUT: {
        size_t left = JxlDecoderReleaseBoxBuffer(dec);
        size_t used = boxcap - left;
        box = realloc(box, boxcap * 2);
        JxlDecoderSetBoxBuffer(dec, box + used, boxcap * 2 - used);
        boxcap *= 2;
        break;
      }
      default:
        break;
    }
  }
done_bufs:
  free(pix);
  free(prev);
  free(jpeg);
  free(box);
  if (ec) {
    for (uint32_t j = 0; j < info.num_extra_channels; j++) free(ec[j]);
    free(ec);
  }
done:
  JxlDecoderDestroy(dec);
  return res;
}

int main(int argc, char **argv) {
  if (argc != 2) {
    fprintf(stderr, "usage: jxl_decode FILE\n");
    return 2;
  }
  FILE *f = fopen(argv[1], "rb");
  if (!f) {
    perror(argv[1]);
    return 2;
  }
  uint8_t *data = NULL;
  size_t size = 0, cap = 0, n;
  do {
    if (size == cap) data = realloc(data, cap = cap ? 2 * cap : 1 << 16);
    n = fread(data + size, 1, cap - size, f);
    size += n;
  } while (n);
  fclose(f);

  JxlSignature sig = JxlSignatureCheck(data, size);
  Mode main_mode = {1, 0, 0, 0, 0, 0};
  Result r = run(data, size, main_mode);
  if (r.error)
    printf("error %s\n", r.error);
  else
    printf("ok %ux%u frames=%d hash=%016llx\n", r.xsize, r.ysize, r.frames, (unsigned long long)r.hash);
  printf("# signature %d\n", (int)sig);

  Mode extra[] = {
      {0, 1, 0, 0, 0, 0}, /* layers, 8-bit */
      {1, 0, 1, 0, 0, 0}, /* progressive flushes */
      {1, 1, 0, 1, 1, 0}, /* boxes and JPEG reconstruction */
      {1, 0, 0, 0, 0, 1}, /* float callback, linear sRGB, tone mapping */
      {0, 0, 0, 0, 0, 2}, /* layers, 12-bit big endian, PQ, no spot colors */
  };
  for (size_t i = 0; i < sizeof extra / sizeof *extra; i++) {
    Result e = run(data, size, extra[i]);
    printf("# pass %zu: %s\n", i + 1, e.error ? e.error : "ok");
  }
  /* Truncated input exercises the streaming paths. */
  if (size > 16) {
    Result t = run(data, size / 2, main_mode);
    printf("# half: %s\n", t.error ? t.error : "ok");
  }
  free(data);
  return 0;
}
