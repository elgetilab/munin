"""Makes a small encoder in the folder given, so that documents can be indexed and searched
without downloading one. Runs in the retrieval image.

Real are its format, its size of 768 numbers, and all code that loads and asks it. It knows
no meanings: each pair of letters has a fixed random vector, and a text is the mean of them.
So texts that share words are near each other, and nothing else can be expected of it.
"""
import string
import sys
import tempfile
from pathlib import Path

import torch
from sentence_transformers import SentenceTransformer
from sentence_transformers.sentence_transformer.modules import Pooling, Transformer
from transformers import BertConfig, BertModel, BertTokenizerFast

signs = string.ascii_lowercase + string.digits
parts = [*signs, *(a + b for a in signs for b in signs)]
words = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", *parts, *("##" + p for p in parts)]

torch.manual_seed(0)
bert = BertModel(BertConfig(vocab_size=len(words), hidden_size=768, num_hidden_layers=0, num_attention_heads=12))
with torch.no_grad():
    # The same wherever in the text, and at the start or inside of a word.
    bert.embeddings.position_embeddings.weight.zero_()
    bert.embeddings.token_type_embeddings.weight.zero_()
    vectors = bert.embeddings.word_embeddings.weight
    vectors[:5] = 0
    vectors[5 + len(parts):] = vectors[5:5 + len(parts)]

with tempfile.TemporaryDirectory() as folder:
    (Path(folder) / "vocab.txt").write_text("\n".join(words))
    tokenizer = BertTokenizerFast.from_pretrained(folder, model_max_length=512)
    if tokenizer.tokenize("Axle") != ["ax", "##le"]:
        sys.exit("the tokenizer did not take our list of words")     # then every text would be the same
    tokenizer.save_pretrained(folder)
    bert.save_pretrained(folder)
    SentenceTransformer(modules=[Transformer(folder, max_seq_length=512), Pooling(768)], device="cpu").save(sys.argv[1])
