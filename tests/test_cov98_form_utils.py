from __future__ import annotations
import math
import pytest
from ui.web.form_utils import *


def test_form_utils_scalar_success_and_failure():
    form={"s":" x ","i":"12","oi":"","f":"1.5","of":"2","b":"YES","empty":""}
    assert form_str(form,"s",strip=True)=="x"
    assert form_str(form,"missing","d")=="d"
    assert form_optional_str(form,"missing","x")=="x"
    assert form_optional_str(form,"empty")==""
    assert form_int(form,"i")==12
    assert form_int(form,"oi",3)==3
    assert form_int(form,"missing",3)==3
    with pytest.raises(ValueError): form_int(form,"missing",required=True)
    assert form_optional_int(form,"oi",4)==4
    assert form_optional_int(form,"missing",4)==4
    assert form_optional_int(form,"i")==12
    assert form_float(form,"f")==1.5
    assert form_float(form,"missing",1.0)==1.0
    with pytest.raises(ValueError): form_float(form,"missing",required=True)
    assert form_optional_float(form,"of")==2.0
    assert form_optional_float(form,"missing",2.0)==2.0
    assert form_bool(form,"b") is True
    assert form_bool(form,"empty",True) is True
    assert form_bool(form,"missing",True) is True
    for key,value in [("s",object()),("i","1x"),("f",math.nan),("f","inf"),("b","nope")]:
        f={key:value}
        fn=form_str if key=="s" else form_int if key=="i" else form_float if key=="f" else form_bool
        with pytest.raises(ValueError): fn(f,key)
