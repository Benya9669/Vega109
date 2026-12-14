import runpy
import pytest
import wave
from pathlib import Path


def test_digital_capture_with_leading_delay_and_gap(tmp_path):
    pcm = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "vega-pcm-check"))
    for width in (2, 3):
        data = pcm["pattern"](44100, width)
        pair = tmp_path / str(width)
        pcm["create"](pair, 44100, width, data)
        tracks = []
        for path in sorted(pair.glob("*.wav")):
            with wave.open(str(path), "rb") as stream:
                tracks.append(stream.readframes(44100))
        assert b"".join(tracks) == data
        for gap in (0, 1, 50):
            file = tmp_path / f"capture-{width}-{gap}.wav"
            with wave.open(str(file), "wb") as stream:
                stream.setparams((2, width, 44100, 0, "NONE", ""))
                stream.writeframes(bytes(40 * width) + bytes(2 * width * gap).join(tracks))
            assert pcm["check"](file, 44100, width, data) == int(gap != 0)


@pytest.mark.parametrize("width,container", [(2,2),(2,3),(3,3),(3,4),(4,4)])
def test_bit_comparison_all_samples_and_frame_alignment(tmp_path,width,container):
    pcm = runpy.run_path(str(Path(__file__).resolve().parents[2]/"scripts/vega-pcm-check"))
    reference = pcm["pattern"](44100, width)
    wav = tmp_path/"signal.wav"
    pcm["single"](wav, 44100, width, reference)
    with pytest.raises(FileExistsError):
        pcm["single"](wav, 44100, width, reference)
    with wave.open(str(wav),"rb") as file:
        data = file.readframes(file.getnframes())
    padded = bytearray(4*44100*container)
    for i in range(width):
        padded[container-width+i::container] = data[i::width]
    def check(prefix, samples):
        with wave.open(str(wav),"wb") as capture:
            capture.setparams((2,container,44100,0,"NONE",""))
            capture.writeframes(bytes(prefix)+samples+bytes(2*container))
        return pcm["check"](wav,44100,width,reference)
    assert check(16*container,padded)==0
    with pytest.raises(ValueError):
        pcm["check"](wav,48000,width,reference)
    assert check(container,padded) == 1
    for offset in (0,-1,len(padded)//2):
        damaged = padded.copy()
        damaged[offset] ^= 1
        assert check(0,damaged) == 1
