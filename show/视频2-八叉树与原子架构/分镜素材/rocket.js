// B001 in the official starting pose. The packed Float32 positions and Uint16
// indices keep the source triangles in order. Region IDs come from B-rocket-regions.json.
(() => {
  'use strict';
  const packedPositions = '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';
  const packedIndices = 'AAABAAIAAgADAAQABAAFAAYABgAHAAgACAAJAAoACgAAAAIAAgAEAAYABgAIAAoAAgAGAAoACwAMAA0ADQAOAA8ADwAQAAAAAAAKABEAEgAJAAgADwAAABEAEgAIABMADQAPABEAEgATABQACwANABEAEgAUABUAFgALABEAEgAVABcAGAAWABEAEgAXABkAGgAYABEAEgAZABsAHAAaABEAEgAbAB0AHgAcABEAEgAdAB8AIAAeABEAEQASAB8AHwAhACIAIgAjACQAJAAlACYAJgAnACgAKAApACoAKgArACwALAAtAC4ALgAvADAAMAAxADIAMgAzADQANAA1ADYANgA3ADgANgA4ADkAMgA0ADYALgAwADIAKgAsAC4AJgAoACoAIgAkACYAEQAfACIAOgAgABEAOwA8ADoAPQA+ADsAPwBAAD0AQQBCAD8AQQA/AD0APQA7ADoAEQAiACYAPQA6ABEAQQA9ABEAEQAmACoAKgAuADIAMgA2ADkAQwBEAEUAKgAyADkAQwBFAEYAKgA5AEMAQQARACoARwBBACoAQwBGAEgARwAqAEMASQBKAEsASwBHAEMAQwBIAEwATABNAE4ATgBPAFAAUABRAFIAUgBTAFQAVABVAFYAVgBXAFgAWABZAFoAWgBbAFwAXABdAF4AXgBfAGAAYABhAGIAYgBJAEsASwBDAEwATABOAFAAUABSAFQAVABWAFgAWABaAFwAXABeAGAAYABiAEsASwBMAFAAUABUAFgAWABcAGAAYABLAFAAUABYAGAASgBJAGMAYwBkAGUAZQA/AEIAQgBKAGMAYwBlAEIARAA4ADcANwBmAGcAZwBoAGkAaQBqAGsAawBsAEUARQBEADcANwBnAGkAaQBrAEUANwBpAEUADwAOAG0ADwBtAG4ADgANAG8ADgBvAG0ADQAMAHAADQBwAG8ADAALAHEADABxAHAACwAWAHIACwByAHEAFgAYAHMAFgBzAHIAGAAaAHQAGAB0AHMAGgAcAHUAGgB1AHQAHAAeAHYAHAB2AHUAHgAgAHcAHgB3AHYAIAA6AHgAIAB4AHcAOgA8AHkAOgB5AHgAPAA7AHoAPAB6AHkAOwA+AHsAOwB7AHoAPgA9AHwAPgB8AHsAPQBAAH0APQB9AHwAQAA/AH4AQAB+AH0APwBlAH8APwB/AH4AZQBkAIAAZQCAAH8AZABjAIEAZACBAIAAYwBJAIIAYwCCAIEASQBiAIMASQCDAIIAYgBhAIQAYgCEAIMAYQBgAIUAYQCFAIQAYABfAIYAYACGAIUAXwBeAIcAXwCHAIYAXgBdAIgAXgCIAIcAXQBcAIkAXQCJAIgAXABbAIoAXACKAIkAWwBaAIsAWwCLAIoAWgBZAIwAWgCMAIsAWQBYAI0AWQCNAIwAWABXAI4AWACOAI0AVwBWAI8AVwCPAI4AVgBVAJAAVgCQAI8AVQBUAJEAVQCRAJAAVABTAJIAVACSAJEAUwBSAJMAUwCTAJIAUgBRAJQAUgCUAJMAUQBQAJUAUQCVAJQAUABPAJYAUACWAJUATwBOAJcATwCXAJYATgBNAJgATgCYAJcATQBMAJkATQCZAJgATABIAJoATACaAJkASABGAJsASACbAJoARgBFAJwARgCcAJsARQBsAJ0ARQCdAJwAbABrAJ4AbACeAJ0AawBqAJ8AawCfAJ4AagBpAKAAagCgAJ8AaQBoAKEAaQChAKAAaABnAKIAaACiAKEAZwBmAKMAZwCjAKIAZgA3AKQAZgCkAKMANwA2AKUANwClAKQANgA1AKYANgCmAKUANQA0AKcANQCnAKYANAAzAKgANACoAKcAMwAyAKkAMwCpAKgAMgAxAKoAMgCqAKkAMQAwAKsAMQCrAKoAMAAvAKwAMACsAKsALwAuAK0ALwCtAKwALgAtAK4ALgCuAK0ALQAsAK8ALQCvAK4ALAArALAALACwAK8AKwAqALEAKwCxALAAKgApALIAKgCyALEAKQAoALMAKQCzALIAKAAnALQAKAC0ALMAJwAmALUAJwC1ALQAJgAlALYAJgC2ALUAJQAkALcAJQC3ALYAJAAjALgAJAC4ALcAIwAiALkAIwC5ALgAIgAhALoAIgC6ALkAIQAfALsAIQC7ALoAHwAdALwAHwC8ALsAHQAbAL0AHQC9ALwAGwAZAL4AGwC+AL0AGQAXAL8AGQC/AL4AFwAVAMAAFwDAAL8AFQAUAMEAFQDBAMAAFAATAMIAFADCAMEAEwAIAMMAEwDDAMIACAAHAMQACADEAMMABwAGAMUABwDFAMQABgAFAMYABgDGAMUABQAEAMcABQDHAMYABAADAMgABADIAMcAAwACAMkAAwDJAMgAAgABAMoAAgDKAMkAAQAAAMsAAQDLAMoAAAAQAMwAAADMAMsAEAAPAG4AEABuAMwAzQBuAG0AzQBtAM4AzwDOAG0AbwDQANEAzwBtAG8AzwBvANEAbwBwANIAbwDSANAAcABxANMAcADTANIAcQByANQAcQDUANMAcgBzANUAcgDVANQAcwB0ANYAcwDWANUAdAB1ANcAdADXANYAdQB2ANgAdQDYANcAdgB3ANkAdgDZANgAdwB4ANoAdwDaANkAeAB5ANsAeADbANoAeQB6ANwAeQDcANsAegB7AN0AegDdANwAewB8AN4AewDeAN0AfAB9AN8AfADfAN4AfQB+AOAAfQDgAN8AfgB/AOEAfgDhAOAAfwCAAOIAfwDiAOEAgACBAOMAgADjAOIAgQCCAOQAgQDkAOMAggCDAOUAggDlAOQAgwCEAOYAgwDmAOUAhACFAOcAhADnAOYAhQCGAOgAhQDoAOcAhgCHAOkAhgDpAOgAhwCIAOoAhwDqAOkAiACJAOsAiADrAOoAiQCKAOwAiQDsAOsAigCLAO0AigDtAOwA7gDvAO0AiwCMAPAA7gDtAIsA7gCLAPAA8ACMAI0A8ACNAPEA8QCNAI4A8QCOAPIA8wDyAI4AjwD0APUA8wCOAI8A8wCPAPUAjwCQAPYAjwD2APQAkACRAPcAkAD3APYAkQCSAPgAkQD4APcAkgCTAPkAkgD5APgAkwCUAPoAkwD6APkAlACVAPsAlAD7APoAlQCWAPwAlQD8APsAlgCXAP0AlgD9APwAlwCYAP4AlwD+AP0AmACZAP8AmAD/AP4AmQCaAAABmQAAAf8AmgCbAAEBmgABAQABmwCcAAIBmwACAQEBnACdAAMBnAADAQIBnQCeAAQBnQAEAQMBngCfAAUBngAFAQQBnwCgAAYBnwAGAQUBoAChAAcBoAAHAQYBoQCiAAgBoQAIAQcBogCjAAkBogAJAQgBowCkAAoBowAKAQkBpAClAAsBpAALAQoBpQCmAAwBpQAMAQsBpgCnAA0BpgANAQwBpwCoAA4BpwAOAQ0BqACpAA8BqAAPAQ4BqQCqABABqQAQAQ8BqgCrABEBqgARARABEgETAREBqwCsABQBEgERAasAEgGrABQBrACtABUBrAAVARQBrQCuABYBrQAWARUBFwEWAa4ArwAYARkBFwGuAK8AFwGvABkBrwCwABoBrwAaARgBsACxABsBsAAbARoBsQCyABwBsQAcARsBsgCzAB0BsgAdARwBswC0AB4BswAeAR0BtAC1AB8BtAAfAR4BtQC2ACABtQAgAR8BtgC3ACEBtgAhASABtwC4ACIBtwAiASEBuAC5ACMBuAAjASIBuQC6ACQBuQAkASMBugC7ACUBugAlASQBuwC8ACYBuwAmASUBvAC9ACcBvAAnASYBvQC+ACgBvQAoAScBvgC/ACkBvgApASgBvwDAACoBvwAqASkBwADBACsBwAArASoBwQDCACwBwQAsASsBwgDDAC0BwgAtASwBwwDEAC4BwwAuAS0BxADFAC8BxAAvAS4BxQDGADABxQAwAS8BxgDHADEBxgAxATABxwDIADIBxwAyATEByADJADMByAAzATIByQDKADQByQA0ATMBygDLADUBygA1ATQBNgE3ATUBywDMADgBNgE1AcsANgHLADgBzABuAM0AzADNADgBOQE6ATsBOQE7ATwBPQHRANAA0AA+AToBOgE5AT0BPQHQADoB0ADSAD8B0AA/AT4B0gDTAEAB0gBAAT8B0wDUAEEB0wBBAUAB1ADVAEIB1ABCAUEB1QDWAEMB1QBDAUIB1gDXAEQB1gBEAUMB1wDYAEUB1wBFAUQB2ADZAEYB2ABGAUUB2QDaAEcB2QBHAUYB2gDbAEgB2gBIAUcB2wDcAEkB2wBJAUgB3ADdAEoB3ABKAUkB3QDeAEsB3QBLAUoB3gDfAEwB3gBMAUsB3wDgAE0B3wBNAUwB4ADhAE4B4ABOAU0B4QDiAE8B4QBPAU4B4gDjAFAB4gBQAU8B4wDkAFEB4wBRAVAB5ADlAFIB5ABSAVEB5QDmAFMB5QBTAVIB5gDnAFQB5gBUAVMB5wDoAFUB5wBVAVQB6ADpAFYB6ABWAVUB6QDqAFcB6QBXAVYB6gDrAFgB6gBYAVcB6wDsAFkB6wBZAVgB7ADtAFoB7ABaAVkBWwFcAV0BXQFaAe0A7QDvAFsBWwFdAe0AXgFfAV0BXgFdAVwBYAFfAV4BYAFeAWEBYgH1APQA9ABjAWABYAFhAWIBYgH0AGAB9AD2AGQB9ABkAWMB9gD3AGUB9gBlAWQB9wD4AGYB9wBmAWUB+AD5AGcB+ABnAWYB+QD6AGgB+QBoAWcB+gD7AGkB+gBpAWgB+wD8AGoB+wBqAWkB/AD9AGsB/ABrAWoB/QD+AGwB/QBsAWsB/gD/AG0B/gBtAWwB/wAAAW4B/wBuAW0BAAEBAW8BAAFvAW4BAQECAXABAQFwAW8BAgEDAXEBAgFxAXABAwEEAXIBAwFyAXEBBAEFAXMBBAFzAXIBBQEGAXQBBQF0AXMBBgEHAXUBBgF1AXQBBwEIAXYBBwF2AXUBCAEJAXcBCAF3AXYBCQEKAXgBCQF4AXcBCgELAXkBCgF5AXgBCwEMAXoBCwF6AXkBDAENAXsBDAF7AXoBDQEOAXwBDQF8AXsBDgEPAX0BDgF9AXwBDwEQAX4BDwF+AX0BEAERAX8BEAF/AX4BgAGBAYIBggF/AREBEQETAYABgAGCAREBgwGEAYIBgwGCAYEBhQGGAYQBhQGEAYMBhwEZARgBGAGIAYYBhgGFAYcBhwEYAYYBGAEaAYkBGAGJAYgBGgEbAYoBGgGKAYkBGwEcAYsBGwGLAYoBHAEdAYwBHAGMAYsBHQEeAY0BHQGNAYwBHgEfAY4BHgGOAY0BHwEgAY8BHwGPAY4BIAEhAZABIAGQAY8BIQEiAZEBIQGRAZABIgEjAZIBIgGSAZEBIwEkAZMBIwGTAZIBJAElAZQBJAGUAZMBJQEmAZUBJQGVAZQBJgEnAZYBJgGWAZUBJwEoAZcBJwGXAZYBKAEpAZgBKAGYAZcBKQEqAZkBKQGZAZgBKgErAZoBKgGaAZkBKwEsAZsBKwGbAZoBLAEtAZwBLAGcAZsBLQEuAZ0BLQGdAZwBLgEvAZ4BLgGeAZ0BLwEwAZ8BLwGfAZ4BMAExAaABMAGgAZ8BMQEyAaEBMQGhAaABMgEzAaIBMgGiAaEBMwE0AaMBMwGjAaIBNAE1AaQBNAGkAaMBpQGmAacBpwGkATUBNQE3AaUBpQGnATUBPAE7AacBPAGnAaYBOwE6AagBOwGoAakBOgE+AaoBOgGqAagBPgE/AasBPgGrAaoBPwFAAawBPwGsAasBQAFBAa0BQAGtAawBQQFCAa4BQQGuAa0BQgFDAa8BQgGvAa4BQwFEAbABQwGwAa8BRAFFAbEBRAGxAbABRQFGAbIBRQGyAbEBRgFHAbMBRgGzAbIBRwFIAbQBRwG0AbMBSAFJAbUBSAG1AbQBSQFKAbYBSQG2AbUBSgFLAbcBSgG3AbYBSwFMAbgBSwG4AbcBTAFNAbkBTAG5AbgBTQFOAboBTQG6AbkBTgFPAbsBTgG7AboBTwFQAbwBTwG8AbsBUAFRAb0BUAG9AbwBUQFSAb4BUQG+Ab0BUgFTAb8BUgG/Ab4BUwFUAcABUwHAAb8BVAFVAcEBVAHBAcABVQFWAcIBVQHCAcEBVgFXAcMBVgHDAcIBVwFYAcQBVwHEAcMBWAFZAcUBWAHFAcQBWQFaAcYBWQHGAcUBWgFdAccBWgHHAcYBXQFfAcgBXQHIAccBXwFgAckBXwHJAcgBYAFjAcoBYAHKAckBYwFkAcsBYwHLAcoBZAFlAcwBZAHMAcsBZQFmAc0BZQHNAcwBZgFnAc4BZgHOAc0BZwFoAc8BZwHPAc4BaAFpAdABaAHQAc8BaQFqAdEBaQHRAdABagFrAdIBagHSAdEBawFsAdMBawHTAdIBbAFtAdQBbAHUAdMBbQFuAdUBbQHVAdQBbgFvAdYBbgHWAdUBbwFwAdcBbwHXAdYBcAFxAdgBcAHYAdcBcQFyAdkBcQHZAdgBcgFzAdoBcgHaAdkBcwF0AdsBcwHbAdoBdAF1AdwBdAHcAdsBdQF2Ad0BdQHdAdwBdgF3Ad4BdgHeAd0BdwF4Ad8BdwHfAd4BeAF5AeABeAHgAd8BeQF6AeEBeQHhAeABegF7AeIBegHiAeEBewF8AeMBewHjAeIBfAF9AeQBfAHkAeMBfQF+AeUBfQHlAeQBfgF/AeYBfgHmAeUBfwGCAecBfwHnAeYBggGEAegBggHoAecBhAGGAekBhAHpAegBhgGIAeoBhgHqAekBiAGJAesBiAHrAeoBiQGKAewBiQHsAesBigGLAe0BigHtAewBiwGMAe4BiwHuAe0BjAGNAe8BjAHvAe4BjQGOAfABjQHwAe8BjgGPAfEBjgHxAfABjwGQAfIBjwHyAfEBkAGRAfMBkAHzAfIBkQGSAfQBkQH0AfMBkgGTAfUBkgH1AfQBkwGUAfYBkwH2AfUBlAGVAfcBlAH3AfYBlQGWAfgBlQH4AfcBlgGXAfkBlgH5AfgBlwGYAfoBlwH6AfkBmAGZAfsBmAH7AfoBmQGaAfwBmQH8AfsBmgGbAf0BmgH9AfwBmwGcAf4BmwH+Af0BnAGdAf8BnAH/Af4BnQGeAQACnQEAAv8BngGfAQECngEBAgACnwGgAQICnwECAgECoAGhAQMCoAEDAgICoQGiAQQCoQEEAgMCogGjAQUCogEFAgQCowGkAQYCowEGAgUCpAGnAQcCpAEHAgYCpwE7AakBpwGpAQcCqQGoAQgCqQEIAgkCqAGqAQoCqAEKAggCqgGrAQsCqgELAgoCqwGsAQwCqwEMAgsCrAGtAQ0CrAENAgwCrQGuAQ4CrQEOAg0CrgGvAQ8CrgEPAg4CrwGwARACrwEQAg8CsAGxARECsAERAhACsQGyARICsQESAhECsgGzARMCsgETAhICswG0ARQCswEUAhMCtAG1ARUCtAEVAhQCtQG2ARYCtQEWAhUCtgG3ARcCtgEXAhYCtwG4ARgCtwEYAhcCuAG5ARkCuAEZAhgCuQG6ARoCuQEaAhkCugG7ARsCugEbAhoCuwG8ARwCuwEcAhsCvAG9AR0CvAEdAhwCvQG+AR4CvQEeAh0CvgG/AR8CvgEfAh4CvwHAASACvwEgAh8CwAHBASECwAEhAiACwQHCASICwQEiAiECwgHDASMCwgEjAiICwwHEASQCwwEkAiMCxAHFASUCxAElAiQCxQHGASYCxQEmAiUCxgHHAScCxgEnAiYCxwHIASgCxwEoAicCyAHJASkCyAEpAigCyQHKASoCyQEqAikCygHLASsCygErAioCywHMASwCywEsAisCzAHNAS0CzAEtAiwCzQHOAS4CzQEuAi0CzgHPAS8CzgEvAi4CzwHQATACzwEwAi8C0AHRATEC0AExAjAC0QHSATIC0QEyAjEC0gHTATMC0gEzAjIC0wHUATQC0wE0AjMC1AHVATUC1AE1AjQC1QHWATYC1QE2AjUC1gHXATcC1gE3AjYC1wHYATgC1wE4AjcC2AHZATkC2AE5AjgC2QHaAToC2QE6AjkC2gHbATsC2gE7AjoC2wHcATwC2wE8AjsC3AHdAT0C3AE9AjwC3QHeAT4C3QE+Aj0C3gHfAT8C3gE/Aj4C3wHgAUAC3wFAAj8C4AHhAUEC4AFBAkAC4QHiAUIC4QFCAkEC4gHjAUMC4gFDAkIC4wHkAUQC4wFEAkMC5AHlAUUC5AFFAkQC5QHmAUYC5QFGAkUC5gHnAUcC5gFHAkYC5wHoAUgC5wFIAkcC6AHpAUkC6AFJAkgC6QHqAUoC6QFKAkkC6gHrAUsC6gFLAkoC6wHsAUwC6wFMAksC7AHtAU0C7AFNAkwC7QHuAU4C7QFOAk0C7gHvAU8C7gFPAk4C7wHwAVAC7wFQAk8C8AHxAVEC8AFRAlAC8QHyAVIC8QFSAlEC8gHzAVMC8gFTAlIC8wH0AVQC8wFUAlMC9AH1AVUC9AFVAlQC9QH2AVYC9QFWAlUC9gH3AVcC9gFXAlYC9wH4AVgC9wFYAlcC+AH5AVkC+AFZAlgC+QH6AVoC+QFaAlkC+gH7AVsC+gFbAloC+wH8AVwC+wFcAlsC/AH9AV0C/AFdAlwC/QH+AV4C/QFeAl0C/gH/AV8C/gFfAl4C/wEAAmAC/wFgAl8CAAIBAmECAAJhAmACAQICAmICAQJiAmECAgIDAmMCAgJjAmICAwIEAmQCAwJkAmMCBAIFAmUCBAJlAmQCBQIGAmYCBQJmAmUCBgIHAmcCBgJnAmYCBwKpAQkCBwIJAmcCCQIIAmgCCAIKAmgCCgILAmgCCwIMAmgCDAINAmgCDQIOAmgCDgIPAmgCDwIQAmgCEAIRAmgCEQISAmgCEgITAmgCEwIUAmgCFAIVAmgCFQIWAmgCFgIXAmgCFwIYAmgCGAIZAmgCGQIaAmgCGgIbAmgCGwIcAmgCHAIdAmgCHQIeAmgCHgIfAmgCHwIgAmgCIAIhAmgCIQIiAmgCIgIjAmgCIwIkAmgCJAIlAmgCJQImAmgCJgInAmgCJwIoAmgCKAIpAmgCKQIqAmgCKgIrAmgCKwIsAmgCLAItAmgCLQIuAmgCLgIvAmgCLwIwAmgCMAIxAmgCMQIyAmgCMgIzAmgCMwI0AmgCNAI1AmgCNQI2AmgCNgI3AmgCNwI4AmgCOAI5AmgCOQI6AmgCOgI7AmgCOwI8AmgCPAI9AmgCPQI+AmgCPgI/AmgCPwJAAmgCQAJBAmgCQQJCAmgCQgJDAmgCQwJEAmgCRAJFAmgCRQJGAmgCRgJHAmgCRwJIAmgCSAJJAmgCSQJKAmgCSgJLAmgCSwJMAmgCTAJNAmgCTQJOAmgCTgJPAmgCTwJQAmgCUAJRAmgCUQJSAmgCUgJTAmgCUwJUAmgCVAJVAmgCVQJWAmgCVgJXAmgCVwJYAmgCWAJZAmgCWQJaAmgCWgJbAmgCWwJcAmgCXAJdAmgCXQJeAmgCXgJfAmgCXwJgAmgCYAJhAmgCYQJiAmgCYgJjAmgCYwJkAmgCZAJlAmgCZQJmAmgCZgJnAmgCZwIJAmgCNwE2AWkCaQJqAqUBNwFpAqUB0QA9AWsCawJsAs8A0QBrAs8AzgDPAGwCbAJpAjYBbAI2ATgBzQDOAGwCbAI4Ac0AaQJsAmsCaQJrAmoCpgGlAWoCagJrAj0BagI9ATkBPAGmAWoCagI5ATwB7wDuAG0CbQJuAlsB7wBtAlsB9QBiAW8CbwJwAvMA9QBvAvMA8gDzAHACcAJtAu4AcALuAPAA8QDyAHACcALwAPEAbQJwAm8CbQJvAm4CXAFbAW4CbgJvAmIBbgJiAWEBXgFcAW4CbgJhAV4BEwESAXECcQJyAoABEwFxAoABGQGHAXMCcwJ0AhcBGQFzAhcBFgEXAXQCdAJxAhIBdAISARQBFQEWAXQCdAIUARUBcQJ0AnMCcQJzAnICgQGAAXICcgJzAocBcgKHAYUBgwGBAXICcgKFAYMBdQJ2AjgAdQI4AEQAdwJ1AkQAdwJEAEMAOQB4AncCOQB3AkMAOAB2AngCOAB4AjkAdQJ3AngCdQJ4AnYCeQJ6AhIAeQISABEAewJ5AhEAewIRAAoACQB8AnsCCQB7AgoAEgB6AnwCEgB8AgkAeQJ7AnwCeQJ8AnoCfQJ+AkcAfQJHAEsAQgB/An0CfQJLAEoAfQJKAEIAQQCAAn8CQQB/AkIARwB+AoACRwCAAkEAfQJ/AoACfQKAAn4C';
  const regions = [{"id":"rocket_body","ranges":[[0,1192]]},{"id":"insertion_pin_1","ranges":[[1247,1256]]},{"id":"insertion_pin_2","ranges":[[1267,1277]]},{"id":"insertion_pin_3","ranges":[[1257,1266]]},{"id":"tail_fin_1","ranges":[[1193,1210]]},{"id":"tail_fin_2","ranges":[[1211,1228]]},{"id":"tail_fin_3","ranges":[[1229,1246]]}];
  function decode(data, Type) {
    return new Type(Uint8Array.from(atob(data), ch => ch.charCodeAt(0)).buffer);
  }
  const xyz = decode(packedPositions, Float32Array);
  const indices = decode(packedIndices, Uint16Array);
  const points = Array.from({length: xyz.length / 3}, (_, i) => [...xyz.subarray(i * 3, i * 3 + 3)]);
  const axisX = .65, axisZ = -.25;
  const zero = [0, 0, 0];
  const triangles = [];
  for (const [part, region] of regions.entries()) {
    const bounds = [[Infinity, Infinity, Infinity], [-Infinity, -Infinity, -Infinity]];
    for (const [start, end] of region.ranges) {
      for (let index = start; index <= end; index++) {
        const verts = [...indices.subarray(index * 3, index * 3 + 3)];
        const [a, b, c] = verts.map(i => points[i]);
        for (const p of [a, b, c]) {
          for (let k = 0; k < 3; k++) {
            bounds[0][k] = Math.min(bounds[0][k], p[k]);
            bounds[1][k] = Math.max(bounds[1][k], p[k]);
          }
        }
        const u = b.map((v,i) => v-a[i]), v = c.map((n,i) => n-a[i]);
        const normal = [u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]];
        const length = Math.hypot(...normal) || 1;
        triangles.push({verts, part, normal: normal.map(n => n/length)});
      }
    }
    region.center = bounds[0].map((n,i) => (n+bounds[1][i])/2);
    const dx = region.center[0]-axisX, dz = region.center[2]-axisZ;
    const d = Math.hypot(dx,dz) || 1;
    region.explode = part === 0 ? zero : part <= 3 ? [0,-.77,0] : [.95*dx/d,0,.95*dz/d];
  }
  function smooth(start, end, p) {
    const t = Math.min(1, Math.max(0, (p-start)/(end-start)));
    return t*t*(3-2*t);
  }
  function camera(cx, cy, scale, yaw, tilt, midY) {
    const co = Math.cos(yaw), si = Math.sin(yaw), ct = Math.cos(tilt), st = Math.sin(tilt);
    const view = [si*ct, st, co*ct];
    const project = ([x,y,z]) => {
      x -= axisX; y -= midY; z -= axisZ;
      const forward = x*si+z*co;
      return [cx+scale*(x*co-z*si), cy-scale*(y*ct-forward*st), forward*ct+y*st];
    };
    return {project, view};
  }
  function mesh(ctx, cam, offsets, emphasis, bottom) {
    const projected = points.map(cam.project);
    const base = cam.project(zero);
    const deltas = offsets.map(v => cam.project(v).map((n,k) => n-base[k]));
    const visible = [];
    for (const face of triangles) {
      const n = face.normal, v = cam.view;
      const facing = n[0]*v[0]+n[1]*v[1]+n[2]*v[2];
      // Leave the real interiors of the original surface regions visible in the exploded view.
      if (facing < .0001 && (face.part === 0 || bottom)) continue;
      const [a,b,c] = face.verts.map(i => projected[i]);
      const delta = deltas[face.part];
      const depth = (a[2]+b[2]+c[2])/3+delta[2];
      visible.push({a,b,c,delta,depth,face,facing});
    }
    visible.sort((a,b) => a.depth-b.depth);
    ctx.lineJoin = 'round';
    for (const {a,b,c,delta,face,facing} of visible) {
      const [dx,dy] = delta;
      const [nx,ny,nz] = face.normal;
      const diffuse = Math.max(0, -.63*nx+.58*ny+.51*nz);
      const edge = Math.pow(1-Math.min(1,Math.abs(facing)),2);
      const tone = .16+.64*diffuse+.24*edge;
      const active = emphasis[face.part];
      const cool = [43+116*tone, 76+123*tone, 84+117*tone];
      const warm = [153+97*tone, 91+101*tone, 57+94*tone];
      const color = cool.map((c,i) => Math.round(c+(warm[i]-c)*active));
      ctx.fillStyle = 'rgb('+color.join(',')+')';
      ctx.beginPath(); ctx.moveTo(a[0]+dx,a[1]+dy);
      ctx.lineTo(b[0]+dx,b[1]+dy);ctx.lineTo(c[0]+dx,c[1]+dy);ctx.closePath();ctx.fill();
      ctx.lineWidth = .68;
      ctx.strokeStyle = ctx.fillStyle;
      ctx.stroke();
      if (!bottom && face.part && active > .05) {
        ctx.lineWidth = .7;
        ctx.strokeStyle = 'rgba(251,226,185,'+(.12*active)+')';
        ctx.stroke();
      }
    }
  }
  const font = '16px "Field Sans","Microsoft YaHei",sans-serif';
  function label(ctx, anchor, x, y, text, warm = false) {
    const ink = warm ? '#f4c28f' : '#b6d2cc';
    ctx.beginPath(); ctx.moveTo(anchor[0],anchor[1]); ctx.lineTo(x+48,y+6); ctx.lineTo(x,y+6);
    ctx.strokeStyle = warm ? '#c99d748f' : '#86aeaa88'; ctx.lineWidth=.9;ctx.stroke();
    ctx.beginPath();ctx.arc(anchor[0],anchor[1],2,0,Math.PI*2);ctx.fillStyle=ink;ctx.fill();
    ctx.font=font;ctx.textAlign='left'; ctx.fillText(text,x,y);
  }
  function pinCells(ctx,cam,grid,index,offset) {
    // AnGrid world Z-up to the model's glTF Y-up. Apply the same display-only
    // separation as the pin, so the evidence follows its own source faces.
    const corners=[[0,0,0],[1,0,0],[1,1,0],[0,1,0],[0,0,1],[1,0,1],[1,1,1],[0,1,1]];
    const edges=[[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]];
    for (const cell of grid.cells) {
      const pts=corners.map(([a,b,c])=>cam.project([cell.x+a*grid.pitch+offset[0],
        cell.z+c*grid.pitch+offset[1],-(cell.y+b*grid.pitch)+offset[2]]));
      const active=cell.morton===window.pinSectionCells.selectedMorton[index];
      ctx.strokeStyle=active?'#ffe0a6':'#a6d7d2ab';ctx.lineWidth=active?1.3:.7;ctx.beginPath();
      for (const [i,j] of edges) {ctx.moveTo(pts[i][0],pts[i][1]);ctx.lineTo(pts[j][0],pts[j][1]);}
      ctx.stroke();
    }
  }
  window.drawRocket = function drawRocket(ctx,w,h,progress) {
    const p = Math.max(0, Math.min(1, progress));
    const fit = Math.min(w/960,h/500);
    ctx.save();
    ctx.translate((w-960*fit)/2,(h-500*fit)/2); ctx.scale(fit,fit);
    const close = 1-smooth(.79,.97,p);
    const motion = regions.map((_,i) => {
      if (!i) return 0;
      const start = i >= 4 ? .09+(i-4)*.058 : .43+(i-1)*.048;
      return smooth(start,start+.16,p)*close;
    });
    const offsets = regions.map((part,i) => part.explode.map(n => n*motion[i]));
    const emphasis = motion.map((t,i) => i ? .18+.82*t : 0);
    const cam = camera(352,223,83,.24+.43*smooth(.12,.72,p),-.13-.25*smooth(.33,.76,p),3.1);
    const aim = (i,shift) => cam.project(regions[i].center.map((c,k) => c+shift[k]));
    // Exploded offsets are presentation-only. The guide begins on the source surface region.
    ctx.save(); ctx.strokeStyle='#e7b58675';ctx.lineWidth=1;ctx.setLineDash([3,5]);
    for (let i=1;i<regions.length;i++) {
      if (motion[i]<.04) continue;
      const a=aim(i,zero),b=aim(i,offsets[i]);
      ctx.beginPath();ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);ctx.stroke();
    }
    ctx.restore();
    mesh(ctx,cam,offsets,emphasis,false);
    const gridIndex=p<.65?0:p<.78?1:2;
    const pinGrid=window.pinSectionCells.stages[gridIndex];
    if(p>=.54) {
      pinCells(ctx,cam,pinGrid,gridIndex,offsets[1]);
    }
    label(ctx,cam.project([axisX-.42,3.7,axisZ+.58]),99,148,'主体');
    if (motion[6]>.09) {
      ctx.save(); ctx.globalAlpha=motion[6];
      label(ctx,aim(6,offsets[6]),70,282,'尾翼 × 3',true);
      ctx.restore();
    }
    if (motion[1]>.08) {
      ctx.save(); ctx.globalAlpha=motion[1];
      label(ctx,aim(1,offsets[1]),145,452,'插脚 × 3',true);
      ctx.restore();
    }
    // A fixed axial view keeps all three original pin footprints legible throughout.
    const cx=729,cy=251;
    ctx.lineWidth=.8;ctx.strokeStyle='#76969873';ctx.beginPath();ctx.arc(cx,cy,111,0,Math.PI*2);ctx.stroke();
    const inset = camera(cx,cy,72,0,-Math.PI/2,3.1);
    const bottomEmphasis=emphasis.slice();
    const selected=smooth(.7,.88,p);
    bottomEmphasis[1]=Math.max(bottomEmphasis[1],selected);
    mesh(ctx,inset,regions.map(() => zero),bottomEmphasis,true);
    if(p>=.54) {
      pinCells(ctx,inset,pinGrid,gridIndex,zero);
      ctx.font=font;ctx.textAlign='center';ctx.fillStyle='#ffce96';
      ctx.fillText('插脚 1 · 截面边界格  '+Math.round(1000*pinGrid.pitch)+' mm',cx,431);
    }
    if (selected>0) {
      const [x,y]=inset.project(regions[1].center);
      ctx.save();ctx.globalAlpha=selected;
      ctx.strokeStyle='#ffce96';ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(x,y,17,0,2*Math.PI);ctx.stroke();
      ctx.beginPath();ctx.moveTo(x+15,y-8);ctx.lineTo(818,147);ctx.lineTo(880,147);ctx.stroke();
      ctx.font=font;ctx.textAlign='left';ctx.fillStyle='#ffce96';ctx.fillText('插脚 1',822,137);
      ctx.restore();
    }
    ctx.font=font;ctx.fillStyle='#b6d2cc';ctx.textAlign='center';ctx.fillText('原位 · 沿轴线仰视',cx,397);
    ctx.restore();
  };
})();
