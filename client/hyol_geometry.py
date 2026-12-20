"""Normalize the discovered CEF game surface independently from browser chrome."""
from dataclasses import dataclass
from PIL import Image

REFERENCE_VIEW = (1,69,1919,1031)


@dataclass(frozen=True)
class GameGeometry:
    window: tuple[int,int,int,int]
    content: tuple[int,int,int,int]

    def __post_init__(self):
        l,t,r,b = self.window
        x1,y1,x2,y2 = self.content
        if not (l <= x1 < x2 <= r and t < y1 < y2 <= b):
            raise ValueError('game surface is not contained in the window')

    def point(self, x, y):
        if not (0 <= x < 1920 and 0 <= y < 1032):
            raise ValueError('reference point outside client')
        l,t,r,b = self.window
        x1,y1,x2,y2 = self.content
        if y < 69:
            return min(r-1,round(l+x*(r-l)/1920)), min(y1-1,round(t+y*(y1-t)/69))
        if not (1 <= x < 1919 and 69 <= y < 1031):
            raise ValueError('content point outside game surface')
        return min(x2-1,round(x1+(x-1)*(x2-x1)/1918)), min(y2-1,round(y1+(y-69)*(y2-y1)/962))

    def normalize(self, raw):
        l,t,r,b = self.window
        x1,y1,x2,y2 = self.content
        if raw.size != (r-l,b-t):
            raise ValueError('capture size changed while reading game surface')
        if (raw.mode == 'RGB' and raw.size == (1920, 1032)
                and (x1-l, y1-t, x2-l, y2-t) == REFERENCE_VIEW):
            # Exact reference geometry. Keep the chrome and mask only the
            # three window borders that the generic paste leaves black.
            result = raw.copy()
            result.info.clear()
            for box in ((0, 69, 1, 1032), (1919, 69, 1920, 1032), (1, 1031, 1919, 1032)):
                result.paste(0, box)
            return result
        result = Image.new('RGB',(1920,1032))
        if (x2-x1, y2-y1) != (1918, 962):
            result._hyol_native_size = (x2-x1, y2-y1)
        native = raw.crop((0,0,r-l,y1-t))
        # CEF tabs follow display DPI, not the width of a maximized window.
        # Retain only this narrow strip so the small X glyph is sampled once.
        if native.size != (1920, 69):
            result._hyol_native_chrome = native
        chrome = native.resize((1920,69),Image.Resampling.BILINEAR)
        pixels = raw.crop((x1-l,y1-t,x2-l,y2-t))
        if (959 <= pixels.width <= 1918 and 481 <= pixels.height <= 962
                and pixels.size != (1918,962)):
            # Preserve evidence before a second resampling blurs the smallest
            # navigation labels. One channel, never more than 1918*962 bytes.
            result._hyol_native_luma = pixels.convert('L')
        content = pixels.resize((1918,962),Image.Resampling.BILINEAR)
        result.paste(chrome,(0,0))
        result.paste(content,(1,69))
        return result


@dataclass(frozen=True)
class BrowserChrome:
    """A missing CEF child permits title observations only. Never map game input."""
    window: tuple[int, int, int, int]
    height: int

    def __post_init__(self):
        l,t,r,b = self.window
        if r <= l or not 0 < self.height < b-t:
            raise ValueError('invalid browser toolbar bounds')

    def point(self, x, y):
        if not (0 <= x < 1920 and 0 <= y < 69):
            raise ValueError('point outside browser chrome')
        l,t,r,_ = self.window
        return min(r-1,round(l+x*(r-l)/1920)), min(t+self.height-1,round(t+y*self.height/69))

    def observe(self, raw):
        l,t,r,b = self.window
        if raw.size != (r-l,b-t):
            raise ValueError('browser capture size changed')
        native = raw.crop((0,0,r-l,self.height))
        frame = Image.new('RGB', (1920,1032))
        if native.size != (1920,69):
            frame._hyol_native_chrome = native
            native = native.resize((1920,69), Image.Resampling.BILINEAR)
        frame.paste(native)
        frame._hyol_chrome_only = True
        frame._hyol_chrome_only_geometry = self
        frame._hyol_observations = {}
        return frame
