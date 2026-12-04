# 输入编码、形状先验与策略

这些方法解释学习系统怎样压缩观测、生成几何或选择动作。对照时要看输出究竟是特征、概率、三角面还是确定性的测量。页码采用本地 PDF 的物理页。源码链接指向核对过的文件版本。

| 论文及方法位置 | 从输入到输出的关键操作 | 实现入口与在 AnGrid 的适用范围 |
| --- | --- | --- |
| [PointNet，第 3–5 页](../../../reference/PointNet.pdf) | 对每个点应用共享映射，逐通道最大池化使全局特征对点的排列不变。能决定池化结果的关键点依赖特征通道。 | 作者的 `get_model` 在点维度调用 `max_pool2d`。可用于候选排序的形状描述；分量最大值无法证明整件是否有孔。[代码](https://github.com/charlesq34/pointnet/blob/2618f72bc1a0fd21b074096e748016960d44ef55/models/pointnet_cls.py#L58) |
| [Transformer，第 4–5 页，图 2、式 1](../../../reference/Transformer.pdf) | 用 Q 和 K 的缩放点积算权重，对 V 加权求和；多头在不同投影子空间计算。 | Tensor2Tensor 的 `dot_product_attention` 展示了权重与 V 相乘的核心步骤。对树节点的注意力值可以排序，对未查子树的距离下界仍要由几何产生。[实现](https://github.com/tensorflow/tensor2tensor/blob/bafdc1b67730430d38d6ab802cbd51f9d053ba2e/tensor2tensor/layers/common_attention.py#L1602) |
| [ViT，第 3 页，图 1](../../../reference/ViT.pdf) | 把等大二维图块映射为向量，附位置编码和分类 token，送入编码器。 | 作者 `VisionTransformer` 用与图块等大、等步长的卷积实现图块投影。可借来组织视图输入；AnGrid 的 4³ 材料砖使用可逆状态编码，两者保留的信息不同。[代码](https://github.com/google-research/vision_transformer/blob/64801f1b3b367b3611cc27a3d45cc22870a36fb3/vit_jax/models_vit.py#L211) |
| [Perceiver，第 2–4 页，图 1](../../../reference/Perceiver.pdf) | 由少量潜向量作查询，对高维输入做交叉注意力，再在潜向量上做自注意力。 | 团队代码 `PerceiverEncoder` 可追输入如何被读入固定长度潜表示。可试作大量候选的学习型排序；压缩表示没有提供每个未读区域的几何证明。[代码](https://github.com/google-deepmind/deepmind-research/blob/f5de0ede8430809180254ee957abf36ed62579ef/perceiver/perceiver.py#L392) |
| [World Models，第 2–4 页，图 4–7](../../../reference/WorldModels.pdf) | VAE 压缩图像，MDN-RNN 根据动作与历史预测下一潜状态分布，控制器从状态选动作。 | 作者 `MDNRNN` 实现混合分布参数和损失。可用于未来观测预测；给定铰链的精确运动由实际运动区间查询处理。[代码](https://github.com/hardmaru/WorldModelsExperiments/blob/fd982b9691a941b52c6addbde29bc801ca6202c8/carracing/rnn/rnn.py#L61) |
| [Zero-1-to-3，第 2–4 页，§3](../../../reference/Zero-1-to-3.pdf) | 用输入图像和相对相机位姿引导扩散采样，生成目标视角。 | 作者 `sample_model` 是单图、视角参数到生成图的入口。新视角可辅助提出缺面假设，生成的背面需要额外观测才能成为测量依据。[代码](https://github.com/cvlab-columbia/zero123/blob/f426883b1a7353d91ddc34a551dd91b6223e4ce8/zero123/gradio_new.py#L75) |
| [LRM，第 4 页，架构图](../../../reference/LRM.pdf) | 单图特征通过交叉注意力写入三平面 token；查询三平面的局部特征，解码颜色和密度并体渲染。 | 独立复现 OpenLRM 的 `ModelLRM.forward_planes` 展示从图像到三平面的一段。可作仅有照片时的资产提议；其尺度、孔洞和背面都需要回读或实测。[独立实现](https://github.com/3DTopia/OpenLRM/blob/3108b6902d27912e1dcdce76970eab51436f5b21/openlrm/models/modeling_lrm.py#L28) |
| [MeshGPT，第 3–5 页，方法总览](../../../reference/MeshGPT.pdf) | 图卷积编码三角面及邻接，残差量化形成词表，解码器还原面坐标；自回归模型学习生成面 token 序列。 | 作者仓库把两段分别写为 `TriangleTokenizationGraphConv` 和 `QuantSoupModelTrainer`。具有生成网格的能力，闭壳、绕序和原面保真仍需独立验证。[词表](https://github.com/audi/MeshGPT/blob/d7796dce0b5d39ac3d9d02484f331504a11b8701/trainer/train_vocabulary.py) · [序列模型](https://github.com/audi/MeshGPT/blob/d7796dce0b5d39ac3d9d02484f331504a11b8701/trainer/train_transformer.py) |

## 《体素的定位》点名的八个方法

这八篇补进了本地 reference。每一行对应一个可在实现中找到的操作，适用范围是学习或感知；AnGrid 现有几何内核未运行表中网络。

| 论文及方法位置 | 方法怎样落到代码 | 给项目的具体启发及限制 |
| --- | --- | --- |
| [PointNet++，第 3–4 页，§3.2](../../../reference/PointNet2.pdf) | 最远点采样确定中心，球查询确定邻域，局部 PointNet 汇聚。作者 `pointnet_sa_module` 把三步接在一起。[源码](https://github.com/charlesq34/pointnet2/blob/42926632a3c33461aebfbee2d829098b30a23aaa/utils/pointnet_util.py#L87) | 多尺度邻域可找局部结构；采样没命中的薄壁仍可能存在。 |
| [Point Transformer，第 3–4 页，§3](../../../reference/PointTransformer.pdf) | 在点邻域里结合相对坐标与内容关系产生向量注意力，再聚合带位置项的特征。作者 `PointTransformerLayer` 实现该层。[源码](https://github.com/POSTECH-CVLab/point-transformer/blob/10d43ab5210fc93ffa15886f2a4c6460cc308780/model/pointtransformer/pointtransformer_seg.py#L7) | 可给多个接触候选排序。权重不携带整个接触面的覆盖保证。 |
| [SECOND，第 5–7 页，§3.1](../../../reference/SECOND.pdf) | 格内点先进入 VFE，骨干在稀疏坐标上卷积，再在下采样特征上检测。作者实现 `SpMiddleFHD` 显示稀疏中间层。[源码](https://github.com/traveller59/second.pytorch/blob/1b2b58bec1c535a06d7785043664c0fc2ee375f9/second/pytorch/models/middle.py#L111) | 同一组活跃格重复跑多个属性交换才有这类批计算需求；点查读库要另测。 |
| [PointPillars，第 3–4 页，图 2](../../../reference/PointPillars.pdf) | 仅沿地面两轴划分柱，柱内点带相对坐标，经 `PillarFeatureNet` 聚合，再由 `PointPillarsScatter` 散射为二维伪图像。[作者源码](https://github.com/nutonomy/second.pytorch/blob/449c7c0d081eaad44f08159f64af26d2a59f1f4c/second/pytorch/models/pointpillars.py#L65) | 占地类任务可优先二维计算；学习得到的柱特征与带高度界的实际支撑格要区分。 |
| [PV-RCNN，第 4–6 页，§3](../../../reference/PV-RCNN.pdf) | 将多尺度体素信息聚到关键点，再向候选框的规则采样位置做 RoI-grid pooling。OpenPCDet 的 `roi_grid_pool` 对应第二阶段。[项目实现](https://github.com/open-mmlab/OpenPCDet/blob/233f849829b6ac19afb8af8837a0246890908755/pcdet/models/roi_heads/pvrcnn_head.py#L64) | 适合“先限区域、再细读”。有限关键点未覆盖的表面仍须保留。 |
| [MonoScene，第 3–4 页，FLoSP](../../../reference/MonoScene.pdf) | 沿视线把二维图像特征分配到三维体素，后续网络预测语义场景。作者的 `FLoSP` 接收投影像素、有效视野和特征。[源码](https://github.com/astra-vision/MonoScene/blob/693051f4d53f238169fb58937cb7d87637b03073/monoscene/models/flosp.py#L5) | 可将图像线索绑定到候选格；同一像素沿深度会对应多个格，不能据此量出净距。 |
| [TPVFormer，第 3–5 页，§3](../../../reference/TPVFormer.pdf) | 用三个正交平面汇聚图像特征。三维位置投到每个平面，再聚合三个位置的特征以预测占据类别。作者 `TPVAggregator` 实现解码聚合。[源码](https://github.com/wzzheng/TPVFormer/blob/459bc060901c9c4920f802252f04b290a449e4a1/tpvformer10/tpv_aggregator.py#L8) | 多轴摘要有利于压缩候选信息；轴向投影重合不足以证明三维相交。 |
| [SurroundOcc，第 3–5 页，图 2–4](../../../reference/SurroundOcc.pdf) | 多相机图像写入多尺度三维体特征，逐级预测占据；训练真值另走多帧点云拼接、重建和体素化。作者 `OccHead` 对应预测端。[源码](https://github.com/weiyithu/SurroundOcc/blob/419bf5b47ee07ef0610950cce5ba99168c506753/projects/mmdet3d_plugin/surroundocc/dense_heads/occ_head.py#L30) | 应当在记录里区分观测、推断与几何证书；训练标签的生成链也有自己的误差。 |
