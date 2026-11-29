# 给几何演示选旁白

本片已选定第二轮的 **04 电台男主播**。生成后续旁白可直接使用文档里的 PowerShell 命令。[电台男主播调用说明](电台男主播调用说明.md)

两轮样音都用 MiniMax `speech-2.8-hd`、1 倍语速合成，读的是同一段话。

> 能不能去掉传话，让 AI 更轻量、更原生地理解三维？在代码里，这就是一棵最简单的八叉树。

## 第二轮试听

[连续播放四种音色，约 41 秒](第二轮试听/four-voices.mp3)。每两段之间留了一秒空白。

| 起点 | 单独试听 | 说话风格 | 系统音色 ID |
| --- | --- | --- | --- |
| 0:00 | [温暖闺蜜](<第二轮试听/01 温暖闺蜜.mp3>) | 亲切的女声，像朋友一起看演示 | `Chinese (Mandarin)_Warm_Bestie` |
| 0:09.5 | [率真弟弟](<第二轮试听/02 率真弟弟.mp3>) | 直率的少年声，适合学生视角 | `Chinese (Mandarin)_Straightforward_Boy` |
| 0:20.1 | [清脆少女](<第二轮试听/03 清脆少女.mp3>) | 明亮的女声，适合活泼的开场 | `Chinese (Mandarin)_Crisp_Girl` |
| 0:30.9 | [电台男主播](<第二轮试听/04 电台男主播.mp3>) | 电台口吻的男声，适合慢慢引入话题 | `Chinese (Mandarin)_Radio_Host` |

## 第一轮试听

| 本地试听 | 实测时长 | 适合拿来比较的地方 | 系统音色 ID |
| --- | ---: | --- | --- |
| [温润青年](温润青年.mp3) | 8.46 秒 | 第一句的反问像不像作者在邀请观众一起想？ | `Chinese (Mandarin)_Gentle_Youth` |
| [新闻女声](新闻女声.mp3) | 9.68 秒 | 想要正式的演示风格时，听“AI”和“八叉树”是否一遍就能听清。 | `Chinese (Mandarin)_News_Anchor` |
| [沉稳高管](沉稳高管.mp3) | 8.60 秒 | 想让观众多看一眼方块动画时，听两句话之间的停顿。 | `Chinese (Mandarin)_Reliable_Executive` |

把三份样音各放一遍。选出最喜欢的两种后，对着 00:12–00:21 的方块转场再听第一句，留意“去掉传话”之后有没有给画面留半拍。两句拼在一起只为比较音色，表里的时长是整份样音的时长。

## 在 PowerShell 里合成自己的台词

脚本使用 Python 3 标准库。进入本目录，按中文名称或 ID 查找系统音色。直接运行 `voices` 可列出全部，本次接口返回了 327 种。

```powershell
Set-Location -LiteralPath 'D:\CS_homework\creation\AI + GEOMETRY\show\音频合成'
python .\minimax_tts.py voices '电台男主播'
```

脚本会提示隐藏输入 MiniMax 中国站 API Key，粘贴后按回车。已有 `MINIMAX_API_KEY` 环境变量时会直接读取。复制查询结果中的完整音色 ID，保留英文括号和空格。

```powershell
python .\minimax_tts.py speak --voice 'Chinese (Mandarin)_Radio_Host' --text '能不能去掉传话，让 AI 更轻量、更原生地理解三维？' --out '.\开场反问.mp3'
```

要读整段，把一个镜头的旁白单独存成 UTF-8 纯文本文件，再执行下面的命令。默认语速是 1，`--speed 0.95` 可稍微放慢。每次试音取一个新文件名，便于回听比较。

```powershell
python .\minimax_tts.py speak --voice 'Chinese (Mandarin)_Radio_Host' --file '.\旁白.txt' --speed 0.95 --out '.\旁白-095.mp3'
```

脚本用中国站的 `/v1/get_voice` 查询音色，用 `/v1/t2a_v2` 合成 32 kHz 单声道 MP3。默认 HD 模型的公开价格为每万计费字符 3.50 元，指定 `--model speech-2.8-turbo` 为每万计费字符 2.00 元。一个汉字按两个计费字符计算。[音色查询](https://platform.minimaxi.com/docs/api-reference/voice-management-get) · [同步合成](https://platform.minimaxi.com/docs/api-reference/speech-t2a-http) · [官方定价](https://platform.minimaxi.com/docs/pricing/overview)

想试听更多音色，可以先在网页音色库筛选普通话，再用同一句开场词比较喜欢的声音。[官方音色库](https://www.minimax.cn/audio/voices)
