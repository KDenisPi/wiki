/**
 * @file item_parser.h
 * @author Denis Kudia (dkudja@gmail.com)
 * @brief
 * @version 0.1
 * @date 2025-08-13
 *
 * @copyright Copyright (c) 2025
 *
 */

#ifndef WIKI_ITEM_PARSER_H_
#define WIKI_ITEM_PARSER_H_

#include <memory>
#include <atomic>
#include <chrono>
#include <tuple>
#include <fstream>
#include <string>
#include <vector>

#include "rapidjson/document.h"

#include "defines.h"
#include "gconfig.h"
#include "prop_dict.h"
#include "receiver.h"

namespace wiki {

using doc_ptr = std::shared_ptr<rapidjson::Document>;

/**
 * @brief
 * 0 - property ID
 * 1 - key value for this data item
 * 2 - type of key value
 * 3 - additional parameter
 */
using data_value = std::vector<std::string>; //std::tuple<std::string, std::string, std::string, std::string>;


class ItemParser : public GConfig {
public:
    /**
     * @brief Construct a new Item Parser object
     *
     * @param index
     * @param sync
     * @param buffer
     */
    ItemParser(const int index,
        std::atomic_int* sync,
        const std::shared_ptr<char>& buffer,
        const std::shared_ptr<Properties>& props,
        const std::shared_ptr<Receiver>& receiver
    )
        : _index(index), _sync(sync), _buffer(buffer), _props(props), _receiver(receiver) {

        const std::string f_name = "iparser_" + std::to_string(index) + ".log";
        logFile.open(f_name, std::ios::out | std::ios::app);
        if(logFile.is_open()){
            logFile.seekg(0, std::fstream::end);
        }
    }

    /**
     * @brief Destroy the Item Parser object
     *
     */
    virtual ~ItemParser() {
        if(logFile.is_open()){
            logFile.close();
        }

        release();
    }

    /**
     * @brief
     *
     * @param buff
     * @return true
     * @return false
     */
    bool load(const char* buff){

        //Release JSON object (?)
        release();

        ptr_doc = std::make_shared<rapidjson::Document>();
        ptr_doc->Parse(buff);
        if(ptr_doc->HasParseError()){
            char msg_buff[40];
            auto err = ptr_doc->GetParseError();
            std::string msg = "Parse error: " + std::to_string(err) + " Offset: " + std::to_string(ptr_doc->GetErrorOffset());

            if( strlen(buff) >= sizeof(msg_buff))
                std::strncpy(msg_buff, buff, sizeof(msg_buff));
            else
                std::strncpy(msg_buff, buff, strlen(buff));

            log(msg + "[" + std::string(msg_buff) + "]");
            return false;
        }
        return true;
    }

    /**
     * @brief
     *
     */
    inline void release(){
        if(ptr_doc){
            ptr_doc.reset();
        }
    }

    /**
     * @brief
     *
     * @param str
     */
    void log(const std::string& str){
        if(logFile.is_open()){
            logFile << str << std::endl;
        }
    }

    const std::string s_id = "id";
    const std::string s_label = "labels";
    const std::string s_descr = "descriptions";
    const std::string s_aliases = "aliases";
    const std::string s_lng_en = "en";
    const std::string s_lng_mul = "mul";
    const std::string s_claims = "claims";
    const std::string s_value = "value";
    const std::string s_property = "property";

    const std::string s_mainsnak = "mainsnak";
    const std::string s_snaktype = "snaktype";
    const std::string s_datatype = "datatype";
    const std::string s_datavalue = "datavalue";
    const std::string s_type = "type";
    const std::string s_entity_type = "entity-type";
    const std::string s_time = "time";
    const std::string s_tmz = "timezone";

    const std::string s_qualifiers = "qualifiers";
    const std::string s_qualifiers_order = "qualifiers-order";

    const std::string s_sitelinks = "sitelinks";
    const std::string s_title = "title";

    const std::string s_P31 = "P31"; //"Instance of" property

    const std::string empty_val = "0";

    //P4649;identity of subject in context
    //P805;statement is subject of;(qualifying) item that describes the relation identified in this statement
    std::vector<std::string> q_props = {"P4649", "P805"};

    //P580;start time;P582;end time - as qualifiers these date the STATEMENT
    //rather than the item: "position held: Tsar of All Russia" qualified
    //P580 1682, P582 1725 is how a reign is written down. Read for attribute
    //claims only, so that an office, a citizenship or a residence can say for
    //how long it was true.
    const std::string s_P580 = "P580";
    const std::string s_P582 = "P582";


    /**
     * @brief
     *
     */
    virtual void process(){}

    /**
     * @brief
     *
     * @return const std::shared_ptr<rapidjson::Document>
     */
    const doc_ptr get() {
        return ptr_doc;
    }

    /**
     * @brief Get the name object
     *
     * @param doc
     * @param name
     * @return auto
     */
    inline auto get_name(const doc_ptr& doc, const std::string& name) const {
        auto val = doc->FindMember(name.c_str());
        return (val == doc->MemberEnd() ? std::string() : std::string(val->value.GetString()));
    }

    /**
     * @brief Get the str value object
     *
     * @param it
     * @param name
     * @return const auto
     */
     inline const auto get_str_value(const rapidjson::Value::ConstMemberIterator& it, const std::string& name){
        auto val = it->value.FindMember(name.c_str());
        return (val == it->value.MemberEnd() ? std::string() : std::string(val->value.GetString()));
    }

    /**
     * @brief Get the obj str value object
     *
     * @param obj
     * @param name
     * @return const auto
     */
    inline const auto get_obj_str_value(const rapidjson::Value::ConstObject& obj, const std::string& name){
        const auto item = obj.FindMember(name.c_str());
        return (obj.MemberEnd() == item ? std::string() : std::string(item->value.GetString()));
    }

    /**
     * @brief Get the number value object
     *
     * @tparam T
     * @param it
     * @param name
     * @return T
     */
    template <typename T>
    inline T get_number_value(const rapidjson::Value::ConstMemberIterator& it, const std::string& name){
        auto val = it->value.FindMember(name.c_str());
        if( val == it->value.MemberEnd() ){
            return (T)0;
        }
        if(val->value.IsInt()){
            return val->value.GetInt();
        }
        if(val->value.IsFloat()){
            return val->value.GetFloat();
        }
        if(val->value.IsInt64()){
            return (T)val->value.GetInt64();
        }

        return (T)0;
    }

    /**
     * @brief
     *
     * @param obj
     * @return const data_value
     */
    const data_value parse_qualifiers(const rapidjson::Value::ConstObject& obj){

        const auto q_order = obj.FindMember(s_qualifiers_order.c_str());
        if(obj.MemberEnd() != q_order){
            const auto q_order_ar = q_order->value.GetArray();
            for(auto q_data = q_order_ar.Begin(); q_data != q_order_ar.End(); ++q_data){
                const auto q_val = q_data->GetString();
                for(auto p : q_props){
                    if(p == q_val){
                        const auto q_qualifs = obj.FindMember(s_qualifiers.c_str());
                        if(obj.MemberEnd() != q_qualifs){
                            const auto qual_arry = q_qualifs->value.FindMember(p.c_str());    //get PXXX array
                            const auto qual_first = qual_arry->value[0].GetObject();
                            auto res = pasrse_obj_data_value(qual_first);
                            if(!res.empty()){
                                //std::cout << "Q P: " << q_val << " Val: ";
                                //print(res);
                                return res;
                            }
                        }
                    }
                }
            }
        }

        return data_value();
    }

    /**
     * @brief The span a claim was true for, from its start and end qualifiers.
     *
     * Wikidata dates a statement rather than the item: a reign is "position
     * held: Tsar of All Russia" carrying P580 1682 and P582 1725, and a
     * citizenship that lapsed carries the years it held. Both are read raw,
     * in the dump's own "+1682-05-07T00:00:00Z" spelling, and turned into
     * years by the loader with the same expression the event dates use.
     *
     * Either end can be missing on its own - a reign that has not finished,
     * or one whose beginning nobody recorded - so the two are independent and
     * an absent one stays an empty string.
     *
     * @param obj the claim object
     * @param starts set to the P580 value, if the claim carries one
     * @param ends set to the P582 value, if the claim carries one
     */
    void parse_period(const rapidjson::Value::ConstObject& obj,
        std::string& starts, std::string& ends){

        const auto quals = obj.FindMember(s_qualifiers.c_str());
        if(obj.MemberEnd() == quals || !quals->value.IsObject()){
            return;
        }

        for(const auto& p : {s_P580, s_P582}){
            const auto arr = quals->value.FindMember(p.c_str());
            if(quals->value.MemberEnd() == arr || !arr->value.IsArray() || arr->value.Empty()){
                continue;
            }

            const auto val = pasrse_obj_data_value(arr->value[0].GetObject());
            //a qualifier that is not a date is somebody else's modelling
            if(val.empty() || !is_type_time(get(val, 2))){
                continue;
            }

            (p == s_P580 ? starts : ends) = get(val, 1);
        }
    }

    /**
     * @brief
     *
     * @tparam T
     * @param it
     * @param pname
     * @param result
     * @return const int
     */
    template <typename T>
    const int parse_property(const rapidjson::Value::ConstMemberIterator& it, const std::string& pname, std::vector<T>& result){
        if(it->value.IsArray()){
            const auto property_data = it->value.GetArray();
            for(auto p_data = property_data.Begin(); p_data != property_data.End(); ++p_data){
                const auto data_obj = p_data->GetObject();
                const auto mainsnak = data_obj.FindMember(s_mainsnak.c_str());
                if(data_obj.MemberEnd() != mainsnak){
                    auto res = parse_data_value(mainsnak, pname);
                    if( !res.empty() ){
                        //std::cout << "parse_property PP:" << pname << std::endl;
                        //there id date/time - try to find qualifiers
                        if( is_type_time(get(res,2)) ){
                            const auto q_val = parse_qualifiers(data_obj);
                            if( !get(q_val,1).empty() ){
                                res.push_back(get(q_val,0));
                                res.push_back(get(q_val,1));
                            }
                            else{
                                res.push_back(empty_val);
                                res.push_back(empty_val);
                            }
                        }

                        result.push_back(pack<T>(res));
                    }
                }
            }
        }

        return result.size();
    }

    inline const std::string get(const std::vector<std::string>& vals, const int index = 0){
        return ( vals.size() >= index ? vals[index] : std::string());
    }

    /**
     * @brief
     *
     * @tparam T
     * @param data
     * @return const T
     */
    template <typename T>
    const T pack(const data_value& data);

    /**
     * @brief Get the str sub value object
     *
     * @param val
     * @param subn
     * @param sub2n
     * @return auto
     */
    inline auto get_str_sub_value(const rapidjson::Value::ConstMemberIterator& val, const std::string& subn, const std::string& sub2n) const{
        auto g_name = [](auto it){return (it->value.IsString() ? std::string(it->value.GetString()) : std::string());};

        auto sval = val->value.FindMember(subn.c_str());
        if(sval != val->value.MemberEnd()){
            //One more level
            if(!sub2n.empty()){
                if(sval->value.IsObject())
                {
                    auto ssval = sval->value.FindMember(sub2n.c_str());
                    if(sval->value.MemberEnd() != ssval){
                        return g_name(ssval);
                    }
                }
                else if(sval->value.IsArray()){
                    auto ssval = sval->value[0].FindMember(sub2n.c_str());
                    if(sval->value.MemberEnd() != ssval){
                        return g_name(ssval);
                    }
                }
            }
            else{
                return g_name(sval);
            }
        }
        return std::string();
    }

    /**
     * @brief Get the sub name object
     *
     * @param doc
     * @param name
     * @param subn
     * @param sub2n
     * @return auto
     */
    inline auto get_sub_name(const doc_ptr& doc, const std::string& name, const std::string& subn, const std::string& sub2n = "") const {

        auto val = doc->FindMember(name.c_str());
        if(val != doc->MemberEnd()){
            return get_str_sub_value(val, subn, sub2n);
        }

        return std::string();
    }

    /**
     * @brief
     *
     * @return item_info
     */
    item_info parse_item(const std::vector<std::string> lngs = {}){
        std::vector<std::string> lng_info;
        auto doc = get();

        const auto id = get_name(doc, s_id);

        if(id.empty()){ //should not be
            return std::make_tuple(std::string(), lng_info);
        }

        //Wikidata moved labels that read the same in every language into a
        //single "mul" entry, and deleted labels.en for those Items - the
        //2025-09-22 dump has Q762 (Leonardo da Vinci) with labels.mul and no
        //labels.en, which is why 1.6M Items came out of that run unlabelled
        //while their English descriptions, never migrated, came through.
        auto label = get_sub_name(doc, s_label, s_lng_en, s_value);
        if(label.empty()){
            label = get_sub_name(doc, s_label, s_lng_mul, s_value);
        }
        const auto descr = get_sub_name(doc, s_descr, s_lng_en, s_value);

        lng_info.push_back(label);
        lng_info.push_back(descr);

        //Load label and description for another languages
        if(!lngs.empty()){
            for(auto lng : lngs){
                const auto label_lng = get_sub_name(doc, s_label, lng, s_value);
                if(!label_lng.empty()){
                    const auto descr_lng = get_sub_name(doc, s_descr, lng, s_value);
                    lng_info.push_back(lng);
                    lng_info.push_back(label_lng);
                    lng_info.push_back(descr_lng);
                }
            }
        }

        return std::make_tuple(id, lng_info);
    }

    /**
     * @brief The other names an Item goes by: its aliases in English, in
     * "mul" and in each extra language, one row per name.
     *
     * The label is one name and often not the one people use. Beethoven's
     * Symphony No. 3 (Q157489) is labelled "Symphony No. 3", like 40 other
     * Items, and is asked about as the "Eroica", which only its aliases
     * carry. "mul" is read for the reason parse_item reads it: Wikidata moved
     * names that read the same in every language there.
     *
     * @param lngs the extra languages, as for parse_item
     * @return {item, language, alias} for every alias, in the dump's order;
     * empty if the Item has none
     */
    std::vector<data_value> parse_aliases(const std::string& item_id, const std::vector<std::string>& lngs = {}){
        std::vector<data_value> result;

        auto doc = get();
        const auto aliases = doc->FindMember(s_aliases.c_str());
        if(doc->MemberEnd() == aliases || !aliases->value.IsObject()){
            return result;
        }

        std::vector<std::string> wanted = {s_lng_en, s_lng_mul};
        wanted.insert(wanted.end(), lngs.begin(), lngs.end());

        for(const auto& lng : wanted){
            const auto list = aliases->value.FindMember(lng.c_str());
            if(aliases->value.MemberEnd() == list || !list->value.IsArray()){
                continue;
            }
            for(const auto& entry : list->value.GetArray()){
                if(!entry.IsObject()){
                    continue;
                }
                const auto value = entry.FindMember(s_value.c_str());
                if(entry.MemberEnd() == value || !value->value.IsString()){
                    continue;
                }
                const std::string alias(value->value.GetString());
                if(!alias.empty()){
                    result.push_back({item_id, lng, alias});
                }
            }
        }

        return result;
    }

    /**
     * @brief How many Wikipedia editions carry an article for this Item, plus
     * the article title on each site we care about.
     *
     * The count is the notability signal: it separates "World War II" (284
     * sitelinks) from a person with one, which is what decides whose facts are
     * worth asking about. The titles are the join key to the article text -
     * matching on labels instead is unreliable, there are 21 Items labelled
     * "Symphony No. 9" and article titles carry disambiguators that labels
     * do not ("Mercury (planet)").
     *
     * @param sites site keys to pick titles for, e.g. {"enwiki", "ruwiki"}
     * @return count followed by one title per requested site, empty if the
     * Item has no sitelinks at all
     */
    data_value parse_sitelinks(const std::vector<std::string>& sites){
        data_value result;

        auto doc = get();
        const auto sitelinks = doc->FindMember(s_sitelinks.c_str());
        if(doc->MemberEnd() == sitelinks || !sitelinks->value.IsObject()){
            return result;
        }

        const auto sl_obj = sitelinks->value.GetObject();
        result.push_back(std::to_string(sl_obj.MemberCount()));

        for(const auto& site : sites){
            const auto site_val = sl_obj.FindMember(site.c_str());
            result.push_back(sl_obj.MemberEnd() == site_val
                ? std::string() : get_str_value(site_val, s_title));
        }

        return result;
    }

    /**
     * @brief
     *
     * @param dtype
     * @return true
     * @return false
     */
    inline const bool is_type_wikiid(const std::string& dtype) const {
        return (dtype == "wikibase-entityid");
    }

    inline const bool is_type_time(const std::string& dtype) const {
        return (dtype == s_time);
    }

    /**
     * @brief
     *
     * @param it
     * @param prop_name
     * @return const data_value
     */
    data_value parse_data_value(const rapidjson::Value::ConstMemberIterator& it, const std::string& prop_name = ""){
        auto datatype = get_str_value(it, s_datatype);
        auto property = get_str_value(it, s_property);

        data_value result;
        //We are interesting only for properties with specisfied name if it set
        if(!prop_name.empty() && (property != prop_name)){
            return result;
        }

        std::string key_value;
        auto datavalue = it->value.FindMember(s_datavalue.c_str());
        if(it->value.MemberEnd() != datavalue){
            const auto dtype = get_str_value(datavalue, s_type);
            auto value = datavalue->value.FindMember(s_value.c_str());
            if(datavalue->value.MemberEnd() != value){
                if(is_type_wikiid(dtype)){
                    key_value = get_str_value(value, s_id);
                    result.push_back(property);
                    result.push_back(key_value);
                    result.push_back(dtype);
                    result.push_back(std::string());
                }
                else if(is_type_time(dtype)){
                    key_value = get_str_value(value, s_time);
                    auto dmz = get_number_value<int>(value, s_tmz);
                    result.push_back(property);
                    result.push_back(key_value);
                    result.push_back(dtype);
                    result.push_back(std::to_string(dmz));
                }
            }
        }

        return result;
    }


    /**
     * @brief
     *
     * @param obj
     * @param prop_name
     * @return const data_value
     */
    data_value pasrse_obj_data_value(const rapidjson::Value::ConstObject& obj, const std::string& prop_name = ""){
        auto datatype = get_obj_str_value(obj, s_datatype);
        auto property = get_obj_str_value(obj, s_property);

        data_value result;
        //We are interesting only for properties with specisfied name if it set
        if(!prop_name.empty() && (property != prop_name)){
            return result;
        }

        std::string key_value;
        auto datavalue = obj.FindMember(s_datavalue.c_str());
        if(obj.MemberEnd() != datavalue){
            const auto dtype = get_str_value(datavalue, s_type);
            auto value = datavalue->value.FindMember(s_value.c_str());
            if(datavalue->value.MemberEnd() != value){
                if(is_type_wikiid(dtype)){
                    key_value = get_str_value(value, s_id);
                    result.push_back(property);
                    result.push_back(key_value);
                    result.push_back(dtype);
                    result.push_back(std::string());
                }
                else if(is_type_time(dtype)){
                    key_value = get_str_value(value, s_time);
                    auto dmz = get_number_value<int>(value, s_tmz);
                    result.push_back(property);
                    result.push_back(key_value);
                    result.push_back(dtype);
                    result.push_back(std::to_string(dmz));
                }
            }
        }
        return result;
    }

    /**
     * @brief
     *
     * @param value
     * @param label
     */
    void print_type(const rapidjson::Value& value, const std::string& label = ""){
        if(is_debug_print()){
            std::cout << label << " IsObject: " << value.IsObject() << " IsArray: " << value.IsArray() << " IsString: " << value.IsString() << std::endl;
        }
    }

    /**
     * @brief Get the instance of object
     *
     * @param it
     * @param vinsts
     * @return const int
     */
    const int get_instance_of(const rapidjson::Value::ConstMemberIterator& it, prop_ids& vinsts){
        auto res = parse_property<std::string>(it, s_P31, vinsts);
        return res;
    }

    /**
     * @brief Store the non-date dimensions of an item (occupation, country of
     * citizenship, place of birth, genre, ...). The values are item IDs, so
     * they are resolved to labels later through the same Items dictionary.
     *
     * Values are collected instead of stored straight away: an item is only
     * kept if it carries at least one date, and attributes of an item we drop
     * would be rows pointing at nothing.
     *
     * @param it
     * @param item_id
     * @param collected
     * @return number of values collected
     */
    int parse_attribute_claim(const rapidjson::Value::ConstMemberIterator& it, const pID& item_id,
        std::vector<data_value>& collected){

        const auto prop_name = std::string(it->name.GetString());
        if(!_props->is_attribute_property(prop_name)){
            return 0;
        }

        if(!it->value.IsArray()){
            return 0;
        }

        //the claims are walked here rather than through parse_property because
        //the period is a qualifier, and parse_property keeps the claim object
        //to itself. Going through it would also mean changing what it does for
        //dates, and every event row in the extract comes out of that path.
        int stored = 0;
        const auto property_data = it->value.GetArray();
        for(auto p_data = property_data.Begin(); p_data != property_data.End(); ++p_data){
            const auto data_obj = p_data->GetObject();
            const auto mainsnak = data_obj.FindMember(s_mainsnak.c_str());
            if(data_obj.MemberEnd() == mainsnak){
                continue;
            }

            const auto res = parse_data_value(mainsnak, prop_name);
            //keep item values only, an attribute pointing at a date is a modelling error
            if(res.empty() || !is_type_wikiid(get(res, 2))){
                continue;
            }

            const auto value_id = get(res, 1);
            if(value_id.empty()){
                continue;
            }

            //and when the claim says how long it held, keep that beside it
            std::string starts, ends;
            parse_period(data_obj, starts, ends);

            collected.push_back({prop_name, value_id, item_id, starts, ends});
            stored++;
        }

        return stored;
    }

    /**
     * @brief
     *
     * @param it
     */
    int parse_claim(const rapidjson::Value::ConstMemberIterator& it, const pID& item_id, const pID& p31_ID){

        const auto prop_name = std::string(it->name.GetString());
        if(!_props->is_important_property(prop_name)){
            //std::cout << "Skip property: " << prop_name << std::endl;
            //std::cout << prop_name << ";\\|";
            return 0;
        }

        std::vector<data_value> result;
        const auto r_count = parse_property<data_value>(it, prop_name, result);
        //std::cout << "Property: " << prop_name << " Items:" << r_count << std::endl;
        //print(result[0]);

        for(data_value res : result){
            res.push_back(item_id); //Add Item ID
            res.push_back(p31_ID); //Add "Instance of" property value
            const auto id = item_id + "_" + res[0] + "_" + res[1];

            if(is_debug_print()){
                print(res);
            }
            
            if(_receiver){
                _receiver->put_dictionary_value("DataEvents", id, res);
            }
        }
        return result.size();
    }

    /**
     * @brief
     *
     * @param values
     */
    void print(const data_value& values) const{
        if(!is_debug_print())
            return;

        int idx=0;
        for(auto res : values){
            std::cout << idx++ << ": " << res << "; ";
        }
        std::cout << std::endl;
    }

    /**
     * @brief
     *
     * @param v_values
     */
    void print(const std::vector<data_value>& v_values) const{
        if(!is_debug_print())
            return;

        for(auto values : v_values){
            print(values);
        }
    }

    /**
     * @brief
     *
     */
    void worker(){
        auto fn_no_data = [&]() {
            return (0 == _sync->load());
        };

        for(;;){
            while(!is_finish() && fn_no_data());

            if(is_finish()){
                //std::cout << "Finish detected. Index: " << this->_index << std::endl;
                break;
            }

            auto res = load(_buffer.get());
            if(res){
                //Process item information
                auto itm = parse_item(get_languages());
                const auto item_id = std::get<0>(itm);
                if( !item_id.empty() ){
                    int dates_for_item = 0;
                    prop_ids matched;                   //classes of this item we are interested in
                    std::vector<data_value> attributes; //occupation, citizenship, place, ...

                    //Process item claims, one by one
                    auto claims = get()->FindMember(s_claims.c_str());
                    if( get()->MemberEnd() != claims ){
                        //Detect "Instance of" property for this Item
                        auto p31 = claims->value.FindMember(s_P31.c_str());
                        if( claims->value.MemberEnd() != p31){
                            prop_ids pids;
                            auto insts = get_instance_of(p31, pids);

                            //An item often belongs to several classes we care about (a song is
                            //both a musical work and a written work). Keep all of them - the
                            //first match stays on the date rows, so their format does not change.
                            for(auto p31_inst : pids){
                                if(_props->is_useful_instance_of_value(p31_inst)){
                                    matched.push_back(p31_inst);
                                }
                            }

                            if(!matched.empty()){
                                for( auto claim = claims->value.MemberBegin(); claim != claims->value.MemberEnd(); ++claim ){
                                    dates_for_item += parse_claim(claim, item_id, matched.front());
                                    parse_attribute_claim(claim, item_id, attributes);
                                }
                            }
                        }

                    }

                    if(_receiver){
                        if(dates_for_item > 0){
                            _receiver->put_dictionary_value("ItemsExt", item_id, std::get<1>(itm));

                            const auto sites = parse_sitelinks(get_sites());
                            if(!sites.empty()){
                                _receiver->put_dictionary_value("ItemSites", item_id, sites);
                            }

                            //one row per name, keyed by item and running
                            //number: an Item has several aliases in one
                            //language. Not by the name itself - the key is
                            //written unquoted, and a name can hold the ';'
                            //the CSV is split on ("da Vinci; Leonardo")
                            const auto aliases = parse_aliases(item_id, get_languages());
                            for(size_t n = 0; n < aliases.size(); n++){
                                _receiver->put_dictionary_value("ItemAliases",
                                    item_id + "_" + std::to_string(n), aliases[n]);
                            }

                            for(const auto& p31_inst : matched){
                                _receiver->put_dictionary_value("ItemClasses", item_id + "_" + p31_inst,
                                    {item_id, p31_inst});
                            }

                            for(const auto& attr : attributes){
                                //attr is {property, value, item, starts, ends}.
                                //The period is part of the key because the
                                //dictionary keeps one row per key: Napoleon
                                //was Emperor twice, and on item_property_value
                                //alone the second spell would overwrite the
                                //first and the reign would read as one.
                                _receiver->put_dictionary_value("Attributes",
                                    attr[2] + "_" + attr[0] + "_" + attr[1]
                                        + "_" + attr[3] + "_" + attr[4], attr);
                            }
                        }
                        else{
                            _receiver->put_dictionary_value("ItemsExtNotUsed", item_id, std::get<1>(itm));
                        }
                    }
                }

            }

            _sync->store(0);
        }

        //std::cout << "Parse finished. Index: " << this->_index << std::endl;
    }



    /**
     * @brief Set the finish object
     *
     * @return * void
     */
    void set_finish(){
        finish = true;
    }

    /**
     * @brief
     *
     * @return true
     * @return false
     */
    inline const bool is_finish(){
        return finish.load();
    }

private:
    std::shared_ptr<char> _buffer;
    std::shared_ptr<Properties> _props;
    std::shared_ptr<Receiver> _receiver;

    std::atomic_int* _sync;

    doc_ptr ptr_doc;
    int _index = -1;

    std::atomic_bool finish = false;

    std::fstream logFile;
};


} //namespace
#endif